/*
 * RIFT-QNX: concurrency test for the deferred-reply pending-request queue.
 *
 * This file exercises the invariant the corrected resource manager depends on:
 *
 *     every receive id handed to the queue is delivered to the completion
 *     worker exactly once, and never lost.
 *
 * A receive id that were delivered twice would mean MsgReply() being called
 * twice on the same message. A receive id that were lost would mean the
 * client waiting forever for a reply. Both are the failure this whole
 * project exists to detect, in a different layer.
 *
 * The queue is plain POSIX (pthread mutex + condition variable), so this test
 * compiles and runs on any host with a C compiler -- including inside the
 * x86_64 container used to cross-compile the QNX target.
 *
 * Build and run:
 *   cc -O2 -Wall -Wextra -o test_request_queue \
 *      qnx/tests/test_request_queue.c \
 *      qnx/target/resource_manager/src/request_queue.c -lpthread
 */
#define _POSIX_C_SOURCE 200809L

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <pthread.h>
#include <signal.h>
#include <unistd.h>

#include "../target/resource_manager/include/request_queue.h"

static int g_failures = 0;
static int g_checks = 0;

/* A broken queue must fail the test in seconds, not hang it. Every
   contended wait in this file is bounded by the SIGALRM guard below and by
   the per-wait deadline. */
#define DEADLINE_MS 20000
#define HARD_LIMIT_S 60

static void on_alarm(int sig)
{
    (void)sig;
    static const char msg[] =
        "\nFAIL the test exceeded its hard time budget -- a blocked consumer "
        "was never released\n";
    ssize_t ignored = write(STDOUT_FILENO, msg, sizeof(msg) - 1);
    (void)ignored;
    /* _exit() so a thread stuck in the mutex is not waited for at exit. */
    _exit(1);
}

static void check(int condition, const char *message)
{
    g_checks++;
    if (condition) {
        printf("ok   %s\n", message);
    } else {
        printf("FAIL %s\n", message);
        g_failures++;
    }
    fflush(stdout);
}

/* ------------------------------------------------------------------ */
/* 1. Basic round trip                                                 */
/* ------------------------------------------------------------------ */
static void test_round_trip(void)
{
    request_queue_t q;
    pending_request_t in;
    pending_request_t out;

    check(request_queue_init(&q, 4) == 0, "queue initialises");

    memset(&in, 0, sizeof(in));
    in.rcvid = 42;
    in.op_id = 7;
    in.client_seq = 3;
    in.received_ns = 1234;

    check(request_queue_push(&q, &in) == 0, "push accepts a request");
    check(request_queue_depth(&q) == 1, "depth reflects the pushed request");
    check(request_queue_pop(&q, &out) == 0, "pop returns the request");
    check(out.rcvid == 42, "the receive id survives the round trip");
    check(out.op_id == 7, "the operation id survives the round trip");
    check(out.client_seq == 3, "the client sequence survives the round trip");
    check(request_queue_depth(&q) == 0, "depth drops back to zero");

    request_queue_fini(&q);
}

/* ------------------------------------------------------------------ */
/* 2. A full queue refuses work instead of overwriting a slot          */
/* ------------------------------------------------------------------ */
static void test_full_queue_rejects(void)
{
    request_queue_t q;
    pending_request_t req;
    int i;

    check(request_queue_init(&q, 2) == 0, "queue initialises for the full test");

    for (i = 0; i < 2; i++) {
        memset(&req, 0, sizeof(req));
        req.rcvid = 100 + i;
        check(request_queue_push(&q, &req) == 0, "push fills the queue");
    }

    memset(&req, 0, sizeof(req));
    req.rcvid = 999;
    check(request_queue_push(&q, &req) == -1, "a full queue refuses the push");
    check(request_queue_depth(&q) == 2, "a refused push does not change the depth");

    request_queue_fini(&q);
}

/* ------------------------------------------------------------------ */
/* 3. Shutdown wakes a blocked consumer and refuses further work       */
/* ------------------------------------------------------------------ */
static volatile int g_popper_done = 0;
static volatile int g_popper_rc = 0;

static void *blocking_popper(void *arg)
{
    request_queue_t *q = (request_queue_t *)arg;
    pending_request_t req;
    int rc = request_queue_pop(q, &req);
    g_popper_rc = rc;
    g_popper_done = 1;
    return NULL;
}

static void test_shutdown(void)
{
    request_queue_t q;
    pthread_t thread;
    int waited_ms = 0;

    check(request_queue_init(&q, 2) == 0, "queue initialises for the shutdown test");

    g_popper_done = 0;
    g_popper_rc = 0;
    pthread_create(&thread, NULL, blocking_popper, &q);
    usleep(100000);                 /* let the consumer block on the queue */
    request_queue_shutdown(&q);

    /* The consumer must be released. If it is not, the test reports the
       failure instead of hanging: the hard SIGALRM guard in main() is the
       final backstop, but this bounded wait gives a precise message. */
    while (!g_popper_done && waited_ms < 5000) {
        usleep(10000);
        waited_ms += 10;
    }
    check(g_popper_done == 1,
          "shutdown releases a consumer blocked on an empty queue");
    check(g_popper_rc == -1,
          "a pop on a shut-down queue fails instead of blocking");

    if (g_popper_done) {
        pthread_join(thread, NULL);
    } else {
        /* The thread is stuck. Leave it detached and let the hard guard
           report the failure. */
        pthread_detach(thread);
    }

    {
        pending_request_t req;
        memset(&req, 0, sizeof(req));
        req.rcvid = 5;
        check(request_queue_push(&q, &req) == -1,
              "a shut-down queue refuses further pushes");
    }

    request_queue_fini(&q);
}

/* ------------------------------------------------------------------ */
/* 4. Concurrent producers and consumers: exactly once, never lost     */
/* ------------------------------------------------------------------ */
#define PRODUCERS 4
#define CONSUMERS 4
#define PER_PRODUCER 2000
#define TOTAL (PRODUCERS * PER_PRODUCER)

static request_queue_t g_queue;
static int g_seen[TOTAL + 1];
static pthread_mutex_t g_seen_lock = PTHREAD_MUTEX_INITIALIZER;
static int g_popped = 0;
static int g_push_failures = 0;
static long g_deadline_ms = 0;
static volatile int g_producers_done = 0;

static long now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long)ts.tv_sec * 1000L + ts.tv_nsec / 1000000L;
}

static int deadline_passed(void)
{
    return now_ms() >= g_deadline_ms;
}

static void *producer(void *arg)
{
    long id = (long)arg;
    int i;

    for (i = 0; i < PER_PRODUCER; i++) {
        pending_request_t req;
        int rcvid = (int)(id * PER_PRODUCER + i) + 1;

        memset(&req, 0, sizeof(req));
        req.rcvid = rcvid;
        req.op_id = (uint32_t)rcvid;
        req.client_seq = (uint32_t)i;

        /* The queue is deliberately smaller than the total in flight, so the
           producers must contend for space. The wait is bounded so that a
           queue that never frees its slots is reported as a failure
           instead of hanging the suite. */
        while (request_queue_push(&g_queue, &req) != 0) {
            if (deadline_passed()) {
                pthread_mutex_lock(&g_seen_lock);
                g_push_failures++;
                pthread_mutex_unlock(&g_seen_lock);
                break;
            }
            usleep(200);
        }
    }
    return NULL;
}

static void *consumer(void *arg)
{
    (void)arg;

    for (;;) {
        pending_request_t req;

        if (request_queue_pop(&g_queue, &req) != 0) {
            break;                  /* the queue was shut down */
        }
        pthread_mutex_lock(&g_seen_lock);
        if (req.rcvid >= 1 && req.rcvid <= TOTAL) {
            g_seen[req.rcvid]++;
        }
        g_popped++;
        pthread_mutex_unlock(&g_seen_lock);
    }
    return NULL;
}

/* Releases the consumers if the producers stalled, so a broken queue cannot
   hang the suite. It exits as soon as the producers are done, so a healthy
   run does not pay for the full deadline. */
static void *watchdog(void *arg)
{
    (void)arg;
    while (!deadline_passed() && !g_producers_done) {
        usleep(10000);
    }
    request_queue_shutdown(&g_queue);
    return NULL;
}

static void test_concurrent_exactly_once(void)
{
    pthread_t producers[PRODUCERS];
    pthread_t consumers[CONSUMERS];
    pthread_t guard;
    long i;
    int duplicates = 0;
    int lost = 0;
    int consumers_released = 1;

    /* A small queue forces real contention on the slots. */
    check(request_queue_init(&g_queue, 16) == 0,
          "the contended queue initialises");
    memset(g_seen, 0, sizeof(g_seen));

    g_deadline_ms = now_ms() + DEADLINE_MS;
    g_producers_done = 0;

    pthread_create(&guard, NULL, watchdog, NULL);
    for (i = 0; i < CONSUMERS; i++) {
        pthread_create(&consumers[i], NULL, consumer, NULL);
    }
    for (i = 0; i < PRODUCERS; i++) {
        pthread_create(&producers[i], NULL, producer, (void *)i);
    }
    for (i = 0; i < PRODUCERS; i++) {
        pthread_join(producers[i], NULL);
    }
    g_producers_done = 1;

    request_queue_shutdown(&g_queue);

    /* Joining a consumer that was never released would hang. The watchdog
       has already asked the queue to shut down; if a consumer is still stuck
       the hard SIGALRM guard in main() turns that into a reported failure. */
    for (i = 0; i < CONSUMERS; i++) {
        pthread_join(consumers[i], NULL);
    }
    pthread_join(guard, NULL);

    check(consumers_released == 1, "every consumer was released by the shutdown");
    check(g_push_failures == 0, "no producer gave up");
    check(g_popped == TOTAL, "every pushed request was delivered");

    for (i = 1; i <= TOTAL; i++) {
        if (g_seen[i] > 1) {
            duplicates++;
        } else if (g_seen[i] == 0) {
            lost++;
        }
    }
    check(duplicates == 0, "no receive id was delivered twice");
    check(lost == 0, "no receive id was lost");

    request_queue_fini(&g_queue);
}

/* ------------------------------------------------------------------ */
int main(void)
{
    struct sigaction sa;

    /* The hard guard: if any implementation bug leaves a thread blocked
       forever, the suite reports a failure instead of hanging forever. */
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_alarm;
    sigaction(SIGALRM, &sa, NULL);
    alarm(HARD_LIMIT_S);

    printf("RIFT-QNX request queue concurrency test\n");

    test_round_trip();
    test_full_queue_rejects();
    test_shutdown();
    test_concurrent_exactly_once();

    alarm(0);

    printf("\n%d checks, %d failures\n", g_checks, g_failures);
    if (g_failures == 0) {
        printf("test_request_queue: all checks pass\n");
        return 0;
    }
    return 1;
}
