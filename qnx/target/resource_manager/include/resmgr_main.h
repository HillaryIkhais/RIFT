/* Shared definitions for the RIFT-QNX resource manager. */
#ifndef RESMGR_MAIN_H
#define RESMGR_MAIN_H

#include <stdint.h>
#include <sys/iofunc.h>
#include <sys/dispatch.h>

/* Pathname registered with resmgr_attach(); clients open() this path. */
#define RESMGR_PATH "/dev/rift_resmgr"

/* Handler implementation mode. */
enum resmgr_mode {
    MODE_BLOCKING = 0,   /* Version A: slow synchronous operation in the handler */
    MODE_DEFERRED = 1,   /* Version B: deferred completion via MsgReply() */
};

#ifndef DEFAULT_MODE
#define DEFAULT_MODE MODE_BLOCKING
#endif

/* Default thread-pool configuration for the faulty baseline scenario. */
#define DEFAULT_LO_WATER        1
#define DEFAULT_INCREMENT       1
#define DEFAULT_HI_WATER        4
#define DEFAULT_MAXIMUM         4
#define DEFAULT_WORKER_PRIORITY 10
#define DEFAULT_WORKER_STACK_SIZE (512u * 1024u)

/* Simulated device latencies, in nanoseconds. */
#define DEFAULT_BLOCK_NS   250000000L  /* 250 ms inside the blocking handler */
#define DEFAULT_DEVICE_NS   50000000L  /*  50 ms inside the completion worker */

/* Maximum number of in-flight deferred requests. */
#define REQUEST_QUEUE_CAPACITY 256

/* Request payload written by the client. */
typedef struct {
    uint32_t op_id;       /* workload operation identifier */
    uint32_t client_seq;  /* per-client sequence number */
    uint32_t client_id;   /* which client issued the request */
    uint32_t flags;
} rift_request_t;

/* Reply payload. */
typedef struct {
    int32_t  status;
    uint32_t op_id;
    uint32_t client_seq;
    uint64_t completed_ns;
} rift_reply_t;

/* Configuration, overridable from the command line. */
extern int g_resmgr_mode;
extern int g_lo_water;
extern int g_increment;
extern int g_hi_water;
extern int g_maximum;
extern int g_worker_priority;
extern unsigned g_worker_stack_size;
extern long g_block_ns;
extern long g_device_ns;

/* Instrumentation hook. The host analyzer derives worker states from the
   QNX kernel trace; the target does not need to report them itself. */
void resmgr_report_worker_state(int tid, const char *state);

#endif /* RESMGR_MAIN_H */
