/* RIFT-QNX concurrent client workload.
 *
 * Each client process runs N worker threads. Each worker thread opens its own
 * connection to the resource manager and issues requests concurrently, so the
 * number of simultaneously outstanding requests is a function of
 * (clients x threads), which is what actually drives worker exhaustion.
 *
 * Measurements are written as JSONL so the host analyzer can join client-side
 * latency with kernel-trace events by operation id.
 */
#include "load_client.h"

#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

typedef struct {
    const char *path;
    int         client_id;
    int         thread_seq;
    int         requests;
    int         op_len;
    long        budget_ns;
    FILE       *out;
    pthread_mutex_t out_lock;
    /* Aggregates, guarded by stats_lock. */
    pthread_mutex_t stats_lock;
    int         completed;
    int         failed;
    int         budget_breaches;
    int64_t     max_latency_ns;
    int64_t     min_latency_ns;
    int64_t     total_latency_ns;
} worker_ctx_t;

static uint64_t now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

/* The request layout must match rift_request_t in the resource manager. */
typedef struct {
    uint32_t op_id;
    uint32_t client_seq;
    uint32_t client_id;
    uint32_t flags;
} client_request_t;

static void *worker_thread(void *arg)
{
    worker_ctx_t *ctx = (worker_ctx_t *)arg;
    int fd;
    int i;

    /* One connection per worker thread: distinct receive paths give the
       kernel trace distinct client-side thread identities. */
    fd = open(ctx->path, O_RDWR);
    if (fd == -1) {
        pthread_mutex_lock(&ctx->stats_lock);
        ctx->failed += ctx->requests;
        pthread_mutex_unlock(&ctx->stats_lock);
        return NULL;
    }

    for (i = 0; i < ctx->requests; i++) {
        client_request_t req;
        uint32_t op_id;
        int64_t t0, t1, latency;
        ssize_t written;

        /* Operation ids are unique across the whole workload:
           (client_id, thread_seq, seq). */
        op_id = (uint32_t)((ctx->client_id << 16) |
                           (uint32_t)(ctx->thread_seq << 8) |
                           (uint32_t)(i & 0xff));

        req.op_id      = op_id;
        req.client_seq = (uint32_t)i;
        req.client_id  = (uint32_t)ctx->client_id;
        req.flags      = 0;

        t0 = (int64_t)now_ns();
        written = write(fd, &req, sizeof req);
        t1 = (int64_t)now_ns();

        latency = t1 - t0;

        pthread_mutex_lock(&ctx->stats_lock);
        if (written == -1) {
            ctx->failed++;
        } else {
            ctx->completed++;
            ctx->total_latency_ns += latency;
            if (latency > ctx->max_latency_ns) {
                ctx->max_latency_ns = latency;
            }
            if (ctx->min_latency_ns == 0 || latency < ctx->min_latency_ns) {
                ctx->min_latency_ns = latency;
            }
            if (ctx->budget_ns > 0 && latency > ctx->budget_ns) {
                ctx->budget_breaches++;
            }
        }
        pthread_mutex_unlock(&ctx->stats_lock);

        if (ctx->out != NULL) {
            pthread_mutex_lock(&ctx->out_lock);
            fprintf(ctx->out,
                "{\"op_id\":%u,\"client_id\":%d,\"thread_seq\":%d,\"seq\":%d,"
                "\"latency_ns\":%" PRId64 ",\"status\":%d,\"errno\":%d}\n",
                op_id, ctx->client_id, ctx->thread_seq, i, latency,
                (written == -1) ? -1 : 0,
                (written == -1) ? errno : 0);
            pthread_mutex_unlock(&ctx->out_lock);
        }
    }

    close(fd);
    return NULL;
}

int workload_run(client_stats_t *stats, const char *out_path)
{
    worker_ctx_t ctx;
    pthread_t *threads;
    int nthreads = stats->threads > 0 ? stats->threads : 1;
    int per_thread;
    int t;
    int rc = 0;

    if (stats->requests_per_thread <= 0) {
        return -1;
    }
    per_thread = stats->requests_per_thread;

    memset(&ctx, 0, sizeof ctx);
    ctx.path       = RESMGR_CLIENT_PATH;
    ctx.client_id  = stats->client_id;
    ctx.requests   = per_thread;
    ctx.op_len     = DEFAULT_OP_LEN;
    ctx.budget_ns  = stats->budget_ns;
    pthread_mutex_init(&ctx.out_lock, NULL);
    pthread_mutex_init(&ctx.stats_lock, NULL);

    if (out_path != NULL && out_path[0] != '\0') {
        ctx.out = fopen(out_path, "w");
        if (ctx.out == NULL) {
            fprintf(stderr, "load_client: cannot open %s: %s\n", out_path, strerror(errno));
            rc = -1;
            goto done;
        }
    }

    threads = calloc((size_t)nthreads, sizeof *threads);
    if (threads == NULL) {
        rc = -1;
        goto done;
    }

    for (t = 0; t < nthreads; t++) {
        ctx.thread_seq = t;
        if (pthread_create(&threads[t], NULL, worker_thread, &ctx) != 0) {
            fprintf(stderr, "load_client: pthread_create failed: %s\n", strerror(errno));
            rc = -1;
            /* Fall through and join whatever was started. */
            nthreads = t;
            break;
        }
    }

    for (t = 0; t < nthreads; t++) {
        pthread_join(threads[t], NULL);
    }
    free(threads);

    pthread_mutex_lock(&ctx.stats_lock);
    stats->completed       = ctx.completed;
    stats->failed          = ctx.failed;
    stats->budget_breaches = ctx.budget_breaches;
    stats->max_latency_ns  = ctx.max_latency_ns;
    stats->min_latency_ns  = ctx.min_latency_ns;
    stats->total_latency_ns= ctx.total_latency_ns;
    pthread_mutex_unlock(&ctx.stats_lock);

done:
    if (ctx.out != NULL) {
        fclose(ctx.out);
    }
    pthread_mutex_destroy(&ctx.out_lock);
    pthread_mutex_destroy(&ctx.stats_lock);
    return rc;
}

/* ------------------------------------------------------------------ */
/* Standalone mode                                                     */
/* ------------------------------------------------------------------ */

static void usage(const char *argv0)
{
    fprintf(stderr,
        "usage: %s [-c client_id] [-n requests_per_thread] [-t threads]\n"
        "          [-b budget_ns] [-o output_jsonl]\n",
        argv0);
}

int main(int argc, char **argv)
{
    client_stats_t stats;
    const char *out_path = NULL;
    int opt;

    memset(&stats, 0, sizeof stats);
    stats.client_id          = 0;
    stats.threads            = DEFAULT_THREADS_PER_CLIENT;
    stats.requests_per_thread= DEFAULT_REQUESTS;
    stats.budget_ns          = DEFAULT_BUDGET_NS;

    while ((opt = getopt(argc, argv, "c:n:t:b:o:")) != -1) {
        switch (opt) {
        case 'c': stats.client_id = atoi(optarg); break;
        case 'n': stats.requests_per_thread = atoi(optarg); break;
        case 't': stats.threads = atoi(optarg); break;
        case 'b': stats.budget_ns = atol(optarg); break;
        case 'o': out_path = optarg; break;
        default:
            usage(argv[0]);
            return EXIT_FAILURE;
        }
    }

    if (workload_run(&stats, out_path) != 0) {
        fprintf(stderr, "load_client: workload failed\n");
        return EXIT_FAILURE;
    }

    printf("client %d: threads=%d requests/thread=%d completed=%d failed=%d "
           "budget_breaches=%d max_latency_ns=%" PRId64 " min_latency_ns=%" PRId64 "\n",
           stats.client_id, stats.threads, stats.requests_per_thread,
           stats.completed, stats.failed, stats.budget_breaches,
           stats.max_latency_ns, stats.min_latency_ns);
    return EXIT_SUCCESS;
}
