/* RIFT-QNX resource manager.
 *
 * Two handler designs over one binary, selected at build time or at runtime:
 *
 *   MODE_BLOCKING  (Version A, the faulty baseline)
 *       The handler performs a slow synchronous operation inline and then
 *       returns the number of bytes written. The worker stays occupied for
 *       the whole operation, so under concurrent load no worker remains
 *       RECEIVE-blocked and clients SEND-block.
 *
 *   MODE_DEFERRED  (Version B, the corrected design)
 *       The handler saves the receive id, hands the pending operation to a
 *       completion worker, and returns _RESMGR_NOREPLY. The worker returns to
 *       the receive pool immediately; the completion worker later replies with
 *       MsgReply(). Clients legitimately wait in REPLY instead of SEND.
 *
 * Path registration uses resmgr_attach() so the client can open()
 * "/dev/rift_resmgr". The worker pool is a separate thread_pool_create() /
 * thread_pool_start() pair whose attributes (lo_water, increment, hi_water,
 * maximum) are configurable per scenario.
 *
 * API notes (QNX SDP 8.0):
 *   - The POSIX layer tables are resmgr_connect_funcs_t / resmgr_io_funcs_t.
 *     iofunc_func_init() fills them with the default handlers, and only the
 *     two handlers RIFT actually replaces (read and write) are overridden.
 *     The table is never written as a positional initializer: the order of
 *     the members is a header detail, and a positional initializer silently
 *     installs the wrong handler in the wrong slot.
 *   - A write handler reports success by setting the byte count with
 *     _IO_SET_WRITE_NBYTES() and returning EOK; it reports failure by
 *     returning the errno directly; it takes over the reply by returning
 *     _RESMGR_NOREPLY.
 *   - <sys/iofunc.h> must be included before <sys/resmgr.h> (RESMGR_OCB_T)
 *     and <sys/resmgr.h> before <sys/dispatch.h> (THREAD_POOL_PARAM_T).
 */
#include "resmgr_main.h"
#include "request_queue.h"

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <time.h>

#include <sys/dispatch.h>
#include <sys/iofunc.h>
#include <sys/neutrino.h>
#include <sys/resmgr.h>
#include <sys/stat.h>

int g_resmgr_mode = DEFAULT_MODE;

/* Thread-pool attributes. */
int g_lo_water     = DEFAULT_LO_WATER;
int g_increment    = DEFAULT_INCREMENT;
int g_hi_water     = DEFAULT_HI_WATER;
int g_maximum      = DEFAULT_MAXIMUM;
int g_worker_priority = DEFAULT_WORKER_PRIORITY;
unsigned g_worker_stack_size = DEFAULT_WORKER_STACK_SIZE;

/* Simulated device latency inside the blocking handler. */
long g_block_ns = DEFAULT_BLOCK_NS;

/* Simulated device latency performed by the completion worker. */
long g_device_ns = DEFAULT_DEVICE_NS;

static request_queue_t g_pending;
static pthread_t g_completion_tid;
static int g_completion_started = 0;

/* POSIX-layer state. These must outlive the pool: resmgr_attach() stores the
 * pointers, not copies of the structures. */
static resmgr_connect_funcs_t connect_funcs;
static resmgr_io_funcs_t      io_funcs;
static iofunc_attr_t          iofunc_attr;

/* Worker thread attributes. Also referenced by the pool for its whole life. */
static pthread_attr_t worker_attr;
static int            worker_attr_ready = 0;

/* ------------------------------------------------------------------ */
/* Helpers                                                             */
/* ------------------------------------------------------------------ */

static uint64_t now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static void sleep_ns(long ns)
{
    struct timespec req;
    req.tv_sec  = ns / 1000000000L;
    req.tv_nsec = ns % 1000000000L;
    while (nanosleep(&req, &req) == -1 && errno == EINTR) {
        /* resume with the remaining interval */
    }
}

void resmgr_report_worker_state(int tid, const char *state)
{
    (void)tid;
    (void)state;
}

/* ------------------------------------------------------------------ */
/* Version A: blocking handler                                         */
/* ------------------------------------------------------------------ */

/* The slow synchronous operation happens here, inside the worker. The worker
   cannot return to RECEIVE until it finishes, which is precisely the failure
   RIFT-QNX detects. */
static int blocking_handler(resmgr_context_t *ctp, const rift_request_t *req,
                            uint32_t nbytes)
{
    (void)req;

    /* Simulate waiting for device data while this worker stays occupied. */
    sleep_ns(g_block_ns);

    /* Tell the resource-manager library how many bytes were written; it sends
       the reply on our behalf and the client's write() returns that count. */
    _IO_SET_WRITE_NBYTES(ctp, nbytes);
    return EOK;
}

/* ------------------------------------------------------------------ */
/* Version B: deferred completion                                       */
/* ------------------------------------------------------------------ */

/* Completion worker: simulates the device finishing the operation and replies
   to the blocked client. The resource-manager workers are never blocked by
   this operation. */
static void *completion_worker(void *arg)
{
    (void)arg;
    for (;;) {
        pending_request_t pending;

        if (request_queue_pop(&g_pending, &pending) != 0) {
            break;
        }

        /* Simulate the device completing the operation. */
        sleep_ns(g_device_ns);

        /* Reply to the waiting client. The status for an _IO_WRITE reply is
           the number of bytes written -- the same count the blocking
           handler reports. Both modes must present an identical
           client-facing contract, so that the only difference between them
           is *when* the reply arrives, not what it says. */
        int rc = MsgReply(pending.rcvid, (int)pending.nbytes, NULL, 0);
        if (rc == -1) {
            /* The client disconnected before the reply; nothing to unblock. */
            continue;
        }
    }
    return NULL;
}

static int deferred_handler(resmgr_context_t *ctp, const rift_request_t *req,
                            uint32_t nbytes)
{
    pending_request_t pending;

    pending.rcvid       = ctp->rcvid;   /* 1. save the receive id */
    pending.op_id       = req->op_id;
    pending.client_seq  = req->client_seq;
    pending.nbytes      = nbytes;
    pending.received_ns = now_ns();

    /* 2. place the pending operation in the thread-safe queue */
    if (request_queue_push(&g_pending, &pending) != 0) {
        /* Queue full: report backpressure instead of silently dropping.
           Return the errno so the client sees a failed write rather than a
           successful one. */
        return EAGAIN;
    }

    /* 3. return _RESMGR_NOREPLY so the worker returns to the receive pool */
    return _RESMGR_NOREPLY;
}

/* ------------------------------------------------------------------ */
/* I/O handlers                                                        */
/* ------------------------------------------------------------------ */

static int io_write_handler(resmgr_context_t *ctp, io_write_t *msg,
                            RESMGR_OCB_T *ocb)
{
    int    nonblock = 0;
    int    status;
    size_t nbytes;
    size_t avail;
    rift_request_t req;

    /* Verify the client opened the resource for writing and that the
       message is well formed. On failure the errno is returned directly and
       the library turns it into a failed reply for the client. */
    if ((status = iofunc_write_verify(ctp, msg, ocb, &nonblock)) != EOK) {
        return status;
    }

    /* Only a plain write() is supported; pwrite()-style xtypes carry an
       offset header RIFT has no use for. */
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE) {
        return ENOSYS;
    }

    nbytes = _IO_WRITE_GET_NBYTES(msg);

    /* Reject a write that claims more data than the client actually sent.
       ctp->info.srcmsglen is the length of the message as it arrived. */
    if ((size_t)ctp->info.srcmsglen < (size_t)ctp->offset + sizeof(msg->i)) {
        return EBADMSG;
    }
    avail = (size_t)ctp->info.srcmsglen - (size_t)ctp->offset - sizeof(msg->i);
    if (nbytes > avail) {
        return EBADMSG;
    }

    if (nonblock) {
        /* The client asked not to be blocked, so it cannot be served by the
           deferred design. Report that it would block. */
        return EAGAIN;
    }

    if (nbytes < sizeof(rift_request_t)) {
        /* Malformed request payload: report EINVAL to the client. */
        return EINVAL;
    }

    /* Copy the payload out of the receive buffer. The resource-manager
       library is not required to have the whole message resident, so the
       documented way to obtain the data is resmgr_msgget(). */
    if (resmgr_msgget(ctp, &req, sizeof req, sizeof(msg->i)) == -1) {
        return errno;
    }

    if (g_resmgr_mode == MODE_DEFERRED) {
        return deferred_handler(ctp, &req, (uint32_t)nbytes);
    }
    return blocking_handler(ctp, &req, (uint32_t)nbytes);
}

static int io_read_handler(resmgr_context_t *ctp, io_read_t *msg,
                           RESMGR_OCB_T *ocb)
{
    int nonblock = 0;
    int status;

    if ((status = iofunc_read_verify(ctp, msg, ocb, &nonblock)) != EOK) {
        return status;
    }

    /* This resource manager is write-driven: there is no queued read data.
       ctp->status is zeroed before the handler runs, so the client sees a
       clean end-of-file. */
    return EOK;
}

/* ------------------------------------------------------------------ */
/* Main                                                                */
/* ------------------------------------------------------------------ */

static void usage(const char *argv0)
{
    fprintf(stderr,
        "usage: %s [-m mode] [-l lo_water] [-i increment] [-h hi_water]\n"
        "          [-x maximum] [-p priority] [-s stack_bytes]\n"
        "          [-b block_ns] [-d device_ns]\n"
        "  mode 0 = blocking (Version A, faulty baseline)\n"
        "  mode 1 = deferred (Version B, corrected design)\n"
        "  priority 0 = inherit the default worker scheduling policy\n",
        argv0);
}

static int setup_worker_attr(void)
{
    struct sched_param sp;

    if (pthread_attr_init(&worker_attr) != 0) {
        return -1;
    }
    worker_attr_ready = 1;

    if (g_worker_stack_size > 0) {
        pthread_attr_setstacksize(&worker_attr, g_worker_stack_size);
    }

    /* An explicit priority is opt-in. QNX threads are fixed-priority by
       default, but forcing SCHED_FIFO on an unprivileged process can make
       pthread_create() fail, so it is only applied when asked for. */
    if (g_worker_priority > 0) {
        memset(&sp, 0, sizeof sp);
        sp.sched_priority = g_worker_priority;
        pthread_attr_setinheritsched(&worker_attr, PTHREAD_EXPLICIT_SCHED);
        pthread_attr_setschedpolicy(&worker_attr, SCHED_FIFO);
        pthread_attr_setschedparam(&worker_attr, &sp);
    }
    return 0;
}

int main(int argc, char **argv)
{
    dispatch_t *dpp;
    resmgr_attr_t rattr;
    thread_pool_attr_t pool_attr;
    thread_pool_t *pool;
    int opt;

    while ((opt = getopt(argc, argv, "m:l:i:h:x:p:s:b:d:")) != -1) {
        switch (opt) {
        case 'm': g_resmgr_mode = atoi(optarg) ? MODE_DEFERRED : MODE_BLOCKING; break;
        case 'l': g_lo_water = atoi(optarg); break;
        case 'i': g_increment = atoi(optarg); break;
        case 'h': g_hi_water = atoi(optarg); break;
        case 'x': g_maximum = atoi(optarg); break;
        case 'p': g_worker_priority = atoi(optarg); break;
        case 's': g_worker_stack_size = (unsigned)atoi(optarg); break;
        case 'b': g_block_ns = atol(optarg); break;
        case 'd': g_device_ns = atol(optarg); break;
        default:
            usage(argv[0]);
            return EXIT_FAILURE;
        }
    }

    if (g_lo_water < 1) {
        fprintf(stderr, "rift_resmgr: lo_water must be >= 1 to hold a receive reserve\n");
        return EXIT_FAILURE;
    }
    if (g_lo_water > g_hi_water || g_hi_water > g_maximum) {
        fprintf(stderr, "rift_resmgr: require lo_water <= hi_water <= maximum\n");
        return EXIT_FAILURE;
    }
    if (g_maximum > 65535 || g_hi_water > 65535 ||
        g_increment > 65535 || g_lo_water > 65535) {
        fprintf(stderr, "rift_resmgr: pool attributes must fit in unsigned short\n");
        return EXIT_FAILURE;
    }
    if (g_block_ns < 0 || g_device_ns < 0) {
        fprintf(stderr, "rift_resmgr: simulated latencies must not be negative\n");
        return EXIT_FAILURE;
    }

    dpp = dispatch_create();
    if (dpp == NULL) {
        fprintf(stderr, "rift_resmgr: dispatch_create failed: %s\n", strerror(errno));
        return EXIT_FAILURE;
    }

    /* Resource-manager attributes. msg_max_size must hold the _IO_WRITE
       header plus one request payload. */
    memset(&rattr, 0, sizeof rattr);
    rattr.flags        = 0;
    rattr.nparts_max   = 2;
    rattr.msg_max_size = 8192;

    /* POSIX-layer defaults for every message the resource manager does not
       implement itself, then override the two handlers RIFT replaces. */
    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &connect_funcs,
                     _RESMGR_IO_NFUNCS, &io_funcs);
    io_funcs.read  = io_read_handler;
    io_funcs.write = io_write_handler;

    /* Per-name attributes for the device. The POSIX layer binds these into
       the Open Control Block when the client opens the path. */
    iofunc_attr_init(&iofunc_attr, S_IFCHR | 0666, 0, 0);

    /* Register the resource manager in the pathname space so clients can
       open("/dev/rift_resmgr"). */
    if (resmgr_attach(dpp, &rattr, RESMGR_PATH, _FTYPE_ANY, 0,
                       &connect_funcs, &io_funcs, &iofunc_attr) == -1) {
        fprintf(stderr, "rift_resmgr: resmgr_attach(%s) failed: %s\n",
                RESMGR_PATH, strerror(errno));
        return EXIT_FAILURE;
    }

    if (g_resmgr_mode == MODE_DEFERRED) {
        if (request_queue_init(&g_pending, REQUEST_QUEUE_CAPACITY) != 0) {
            fprintf(stderr, "rift_resmgr: request_queue_init failed\n");
            return EXIT_FAILURE;
        }
        if (pthread_create(&g_completion_tid, NULL, completion_worker, NULL) != 0) {
            fprintf(stderr, "rift_resmgr: pthread_create(completion_worker) failed\n");
            return EXIT_FAILURE;
        }
        g_completion_started = 1;
    }

    setup_worker_attr();

    /* Worker pool. The attributes are the subject of the experiment: the
       baseline runs with a deliberately constrained pool. */
    memset(&pool_attr, 0, sizeof pool_attr);
    pool_attr.handle        = dpp;
    /* The dispatch context allocator is used together with the POSIX layer,
       exactly as in the QNX SDP 8.0 thread_pool_create() reference example.
       The casts bridge THREAD_POOL_PARAM_T (resmgr_context_t) and
       dispatch_context_t. */
    pool_attr.context_alloc = (void *)dispatch_context_alloc;
    pool_attr.context_free  = (void *)dispatch_context_free;
    pool_attr.block_func    = (void *)dispatch_block;
    pool_attr.unblock_func  = (void *)dispatch_unblock;
    pool_attr.handler_func  = (void *)dispatch_handler;
    pool_attr.lo_water      = (unsigned short)g_lo_water;
    pool_attr.increment     = (unsigned short)g_increment;
    pool_attr.hi_water      = (unsigned short)g_hi_water;
    pool_attr.maximum       = (unsigned short)g_maximum;
    pool_attr.tid_name      = "rift_resmgr";
    if (worker_attr_ready) {
        pool_attr.attr = &worker_attr;
    }

    pool = thread_pool_create(&pool_attr, POOL_FLAG_EXIT_SELF);
    if (pool == NULL) {
        fprintf(stderr, "rift_resmgr: thread_pool_create failed: %s\n", strerror(errno));
        return EXIT_FAILURE;
    }

    fprintf(stderr,
        "rift_resmgr: ready path=%s mode=%s lo=%d inc=%d hi=%d max=%d block_ns=%ld device_ns=%ld\n",
        RESMGR_PATH,
        (g_resmgr_mode == MODE_DEFERRED) ? "deferred" : "blocking",
        g_lo_water, g_increment, g_hi_water, g_maximum, g_block_ns, g_device_ns);
    fflush(stderr);

    /* Serve requests. With POOL_FLAG_EXIT_SELF this call does not return: the
       calling thread exits and the pool's workers keep serving requests. */
    thread_pool_start(pool);

    /* Only reached if POOL_FLAG_EXIT_SELF is not in effect. */
    if (g_completion_started) {
        request_queue_shutdown(&g_pending);
    }
    return EXIT_FAILURE;
}
