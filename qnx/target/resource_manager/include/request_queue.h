/* Thread-safe pending-request queue for the deferred-completion resource manager.
 *
 * Contract:
 *   - request_queue_push() takes ownership of a receive id (rcvid) and makes it
 *     visible to the completion worker exactly once.
 *   - request_queue_pop() hands a pending request to the completion worker,
 *     which is then responsible for calling MsgReply() on the rcvid.
 *   - A slot is reusable only after it has been popped and replied to, so a
 *     receive id can never be replied to twice.
 */
#ifndef REQUEST_QUEUE_H
#define REQUEST_QUEUE_H

#include <pthread.h>
#include <stdint.h>
#include <stddef.h>

typedef struct {
    int      rcvid;      /* receive id to be replied to; valid only while in_use */
    uint32_t op_id;      /* workload operation identifier */
    uint32_t client_seq; /* per-client sequence number */
    uint32_t nbytes;     /* bytes the client wrote; the MsgReply() status for
                           * an _IO_WRITE must be this count */
    uint64_t received_ns;/* monotonic timestamp of receipt */
} pending_request_t;

typedef struct {
    pending_request_t *slots;
    size_t             capacity;
    size_t             count;      /* slots currently occupied */
    size_t             pushed;     /* total pushes (monotonic counter) */
    size_t             popped;     /* total pops (monotonic counter) */
    size_t             rejected;   /* pushes refused because the queue was full */
    int                shutting_down; /* set by request_queue_shutdown() */
    pthread_mutex_t    lock;
    pthread_cond_t     not_empty;
} request_queue_t;

/* Returns 0 on success, -1 if the queue could not be initialised. */
int  request_queue_init(request_queue_t *q, size_t capacity);
void request_queue_fini(request_queue_t *q);

/* Takes ownership of req->rcvid. Returns 0 on success, -1 if the queue is full
   (in which case the caller must reply to the client itself). */
int  request_queue_push(request_queue_t *q, const pending_request_t *req);

/* Blocks until a request is available. Returns 0 on success, -1 if the queue
   was shut down. */
int  request_queue_pop(request_queue_t *q, pending_request_t *req);

/* Number of requests currently waiting to be completed. */
size_t request_queue_depth(const request_queue_t *q);

/* Wakes every blocked consumer and prevents further pops from blocking. */
void request_queue_shutdown(request_queue_t *q);

#endif /* REQUEST_QUEUE_H */
