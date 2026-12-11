#include "request_queue.h"

#include <errno.h>
#include <stdlib.h>
#include <string.h>

int request_queue_init(request_queue_t *q, size_t capacity)
{
    if (q == NULL || capacity == 0) {
        return -1;
    }
    memset(q, 0, sizeof(*q));
    q->slots = calloc(capacity, sizeof(*q->slots));
    if (q->slots == NULL) {
        return -1;
    }
    q->capacity = capacity;
    /* A free slot is marked by rcvid == -1. calloc() would leave rcvid == 0,
       which is a valid receive id, so every slot must be marked explicitly. */
    for (size_t i = 0; i < capacity; i++) {
        q->slots[i].rcvid = -1;
    }
    if (pthread_mutex_init(&q->lock, NULL) != 0) {
        free(q->slots);
        q->slots = NULL;
        return -1;
    }
    if (pthread_cond_init(&q->not_empty, NULL) != 0) {
        pthread_mutex_destroy(&q->lock);
        free(q->slots);
        q->slots = NULL;
        return -1;
    }
    return 0;
}

void request_queue_fini(request_queue_t *q)
{
    if (q == NULL) {
        return;
    }
    if (q->slots != NULL) {
        free(q->slots);
        q->slots = NULL;
    }
    pthread_cond_destroy(&q->not_empty);
    pthread_mutex_destroy(&q->lock);
}

int request_queue_push(request_queue_t *q, const pending_request_t *req)
{
    if (q == NULL || req == NULL) {
        return -1;
    }

    pthread_mutex_lock(&q->lock);

    /* A queue that is shutting down accepts no more work. */
    if (q->shutting_down) {
        q->rejected++;
        pthread_mutex_unlock(&q->lock);
        return -1;
    }

    /* Find a genuinely free slot. A slot is free when it was never used, or
       when it was popped (the pop path clears rcvid to -1). */
    size_t slot = q->capacity;
    for (size_t i = 0; i < q->capacity; i++) {
        if (q->slots[i].rcvid == -1) {
            slot = i;
            break;
        }
    }

    if (slot == q->capacity) {
        q->rejected++;
        pthread_mutex_unlock(&q->lock);
        return -1;
    }

    q->slots[slot] = *req;
    q->slots[slot].rcvid = req->rcvid;
    q->count++;
    q->pushed++;
    pthread_cond_signal(&q->not_empty);
    pthread_mutex_unlock(&q->lock);
    return 0;
}

int request_queue_pop(request_queue_t *q, pending_request_t *req)
{
    if (q == NULL || req == NULL) {
        return -1;
    }

    pthread_mutex_lock(&q->lock);
    while (q->count == 0) {
        /* The header promises that a pop on a shut-down queue fails rather
           than blocking forever. */
        if (q->shutting_down) {
            pthread_mutex_unlock(&q->lock);
            return -1;
        }
        if (pthread_cond_wait(&q->not_empty, &q->lock) != 0) {
            pthread_mutex_unlock(&q->lock);
            return -1;
        }
    }

    for (size_t i = 0; i < q->capacity; i++) {
        if (q->slots[i].rcvid >= 0) {
            *req = q->slots[i];
            /* Clear the slot so it can be reused. The caller now owns the
               rcvid and is responsible for replying exactly once. */
            q->slots[i].rcvid = -1;
            q->slots[i].op_id = 0;
            q->slots[i].client_seq = 0;
            q->slots[i].received_ns = 0;
            q->count--;
            q->popped++;
            pthread_mutex_unlock(&q->lock);
            return 0;
        }
    }

    q->count--;
    pthread_mutex_unlock(&q->lock);
    return -1;
}

size_t request_queue_depth(const request_queue_t *q)
{
    if (q == NULL) {
        return 0;
    }
    /* Depth is read under the lock by convention; the caller is the only
       reader in the completion worker path. */
    return q->count;
}

void request_queue_shutdown(request_queue_t *q)
{
    if (q == NULL) {
        return;
    }
    pthread_mutex_lock(&q->lock);
    q->shutting_down = 1;
    pthread_cond_broadcast(&q->not_empty);
    pthread_mutex_unlock(&q->lock);
}
