/* RIFT-QNX concurrent client workload.
 *
 * The client measures completion latency only. It does not attempt to infer
 * how long it spent in the SEND state: that is derived from the QNX kernel
 * trace (THSEND / THREPLY events) by the host analyzer, because a wall-clock
 * measurement around a message send conflates SEND-blocked time with
 * REPLY-blocked time.
 */
#ifndef LOAD_CLIENT_H
#define LOAD_CLIENT_H

#include <stdint.h>

#define RESMGR_CLIENT_PATH "/dev/rift_resmgr"

#define DEFAULT_CLIENTS          8
#define DEFAULT_REQUESTS         40
#define DEFAULT_THREADS_PER_CLIENT 1
#define DEFAULT_OP_LEN           256
#define DEFAULT_BUDGET_NS        100000000L  /* 100 ms */

/* One completed request. */
typedef struct {
    uint32_t op_id;
    uint32_t client_id;
    uint32_t thread_seq;
    uint32_t seq;
    int64_t  latency_ns;   /* total time for the write() to return */
    int32_t  status;       /* 0 on success, -1 on failure */
    int32_t  errno_value;
} client_measurement_t;

/* Aggregate result for one client process. */
typedef struct {
    int      client_id;
    int      threads;
    int      requests_per_thread;
    long     budget_ns;        /* per-request completion budget */
    int      completed;
    int      failed;
    int64_t  max_latency_ns;
    int64_t  min_latency_ns;
    int64_t  total_latency_ns;
    int      budget_breaches; /* completions slower than the configured budget */
} client_stats_t;

/* Runs the workload and writes one JSONL measurement per line to out_path.
   Returns 0 on success, non-zero on failure. */
int workload_run(client_stats_t *stats, const char *out_path);

#endif /* LOAD_CLIENT_H */
