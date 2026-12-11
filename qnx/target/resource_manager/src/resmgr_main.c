/* RIFT-QNX resource manager.
 *
 * Two handler designs over one binary, selected at build time or at runtime:
 *
 *   MODE_BLOCKING  (Version A, the faulty baseline)
 *       The handler performs a slow synchronous operation inline and then
 *       replies. The worker stays occupied for the whole operation, so under
 *       concurrent load no worker remains RECEIVE-blocked and clients
 *       SEND-block.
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
 */
#include "resmgr_main.h"
#include "request_queue.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <time.h>

#include <sys/dispatch.h>
#include <sys/iofunc.h>
#include <sys/neutrino.h>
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
static int blocking_handler(resmgr_context_t *ctp, io_write_t *msg)
{
    int nbytes = msg->i.nbytes;
    const rift_request_t *req;

    if (nbytes < (int)sizeof(rift_request_t)) {
        /* Return the errno and let the resource-manager library send the
           error reply. Passing a *positive* errno as the MsgReply() status
           would look like a byte count to the client, and write() would
           report a successful write of 22 bytes instead of failing. */
        return EINVAL;
    }
    req = (const rift_request_t *)((const unsigned char *)(msg->i + 1));

    /* Simulate waiting for device data while this worker stays occupied. */
    sleep_ns(g_block_ns);

    /* For an _IO_WRITE reply the MsgReply status must be the number of bytes
       written, so report the accepted request length. */
    MsgReply(ctp->rcvid, nbytes, NULL, 0);
    return _RESMGR_NOREPLY;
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

static int deferred_handler(resmgr_context_t *ctp, io_write_t *msg)
{
    int nbytes = msg->i.nbytes;
    const rift_request_t *req;
    pending_request_t pending;

    if (nbytes < (int)sizeof(rift_request_t)) {
        /* Let the library send the error reply -- see blocking_handler(). */
        return EINVAL;
    }
    req = (const rift_request_t *)((const unsigned char *)(msg->i + 1));

    pending.rcvid       = ctp->rcvid;   /* 1. save the receive id */
    pending.op_id       = req->op_id;
    pending.client_seq  = req->client_seq;
    pending.nbytes      = (uint32_t)nbytes;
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

static int io_write_handler(resmgr_context_t *ctp, io_write_t *msg, RESMGR_OCB_T *ocb)
{
    int nonblock = 0;
    int status;

    if ((status = iofunc_write_verify(ctp, msg, ocb, &nonblock)) != EOK) {
        return status;
    }

    if (nonblock) {
        /* The client asked not to be blocked, so it cannot be served by the
           deferred design. Report that it would block. */
        return EAGAIN;
    }

    if (g_resmgr_mode == MODE_DEFERRED) {
        return deferred_handler(ctp, msg);
    }
    return blocking_handler(ctp, msg);
}

static int io_read_handler(resmgr_context_t *ctp, io_read_t *msg, RESMGR_OCB_T *ocb)
{
    int nonblock = 0;
    int status;

    if ((status = iofunc_read_verify(ctp, msg, ocb, &nonblock)) != EOK) {
        return status;
    }

    /* This resource manager is write-driven: there is no queued read data. */
    return 0;
}

static int io_open_handler(resmgr_context_t *ctp, io_open_t *msg, RESMGR_OCB_T *ocb)
{
    int status;

    if ((status = iofunc_open_default(ctp, msg, ocb, NULL)) != EOK) {
        return status;
    }
    return EOK;
}

static int io_unlink_handler(resmgr_context_t *ctp, io_unlink_t *msg, RESMGR_OCB_T *ocb)
{
    return iofunc_unlink_default(ctp, msg, ocb, NULL);
}

static iofunc_funcs_t resmgr_io_funcs = {
    _RESMGR_IO_NFUNCS,
    io_open_handler,
    NULL,               /* close_ocb */
    NULL,               /* stat */
    io_read_handler,
    io_write_handler,
    NULL,               /* lseek */
    io_unlink_handler,
};

static iofunc_connect_t resmgr_connect_funcs = {
    _RESMGR_CONNECT_NFUNCS,
    io_open_handler,
};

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
        "  mode 1 = deferred (Version B, corrected design)\n",
        argv0);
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

    dpp = dispatch_create();
    if (dpp == NULL) {
        fprintf(stderr, "rift_resmgr: dispatch_create failed: %s\n", strerror(errno));
        return EXIT_FAILURE;
    }

    /* Register the resource manager in the pathname space so clients can
       open("/dev/rift_resmgr"). */
    memset(&rattr, 0, sizeof rattr);
    rattr.flags        = 0;
    rattr.nparts_max   = 2;
    rattr.msg_max_size = 8192;

    if (resmgr_attach(dpp, &rattr, RESMGR_PATH, _FTYPE_ANY, 0,
                       &resmgr_connect_funcs, &resmgr_io_funcs, NULL) == -1) {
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

    /* Worker pool. The attributes are the subject of the experiment: the
       baseline runs with a deliberately constrained pool. */
    memset(&pool_attr, 0, sizeof pool_attr);
    pool_attr.handle        = dpp;
    pool_attr.context_alloc = dispatch_context_alloc;
    pool_attr.context_free  = dispatch_context_free;
    pool_attr.block_func    = dispatch_block;
    pool_attr.unblock_func  = dispatch_unblock;
    pool_attr.handler_func  = dispatch_handler;
    pool_attr.lo_water      = g_lo_water;
    pool_attr.increment     = g_increment;
    pool_attr.hi_water      = g_hi_water;
    pool_attr.maximum       = g_maximum;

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

    /* Serve requests. Does not return on success. */
    thread_pool_start(pool);

    if (g_completion_started) {
        request_queue_shutdown(&g_pending);
    }
    return EXIT_FAILURE;
}
