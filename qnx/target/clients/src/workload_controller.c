/* RIFT-QNX workload controller.
 *
 * Spawns N concurrent client processes, each running T worker threads, so the
 * number of simultaneously outstanding requests is clients x threads. This is
 * what actually drives the resource-manager worker pool to exhaustion.
 *
 * Each client writes its measurements to its own JSONL file; the controller
 * concatenates them into one workload result file and prints a summary.
 */
#include "load_client.h"

#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

#define MAX_CLIENTS 64

static void usage(const char *argv0)
{
    fprintf(stderr,
        "usage: %s [-c clients] [-t threads_per_client] [-n requests_per_thread]\n"
        "          [-b budget_ns] [-o output_jsonl] [--client-bin path]\n",
        argv0);
}

int main(int argc, char **argv)
{
    int clients = DEFAULT_CLIENTS;
    int threads = DEFAULT_THREADS_PER_CLIENT;
    int requests = DEFAULT_REQUESTS;
    long budget = DEFAULT_BUDGET_NS;
    const char *out_path = NULL;
    const char *client_bin = "load_client";
    pid_t pids[MAX_CLIENTS];
    char client_out[MAX_CLIENTS][256];
    int i;
    int opt;

    while ((opt = getopt(argc, argv, "c:t:n:b:o:")) != -1) {
        switch (opt) {
        case 'c': clients = atoi(optarg); break;
        case 't': threads = atoi(optarg); break;
        case 'n': requests = atoi(optarg); break;
        case 'b': budget = atol(optarg); break;
        case 'o': out_path = optarg; break;
        default:
            usage(argv[0]);
            return EXIT_FAILURE;
        }
    }

    /* Accept --client-bin separately so it does not collide with getopt. */
    for (i = 1; i < argc - 1; i++) {
        if (strcmp(argv[i], "--client-bin") == 0) {
            client_bin = argv[i + 1];
        }
    }

    if (clients < 1 || clients > MAX_CLIENTS) {
        fprintf(stderr, "workload_controller: clients must be 1..%d\n", MAX_CLIENTS);
        return EXIT_FAILURE;
    }
    if (threads < 1) {
        fprintf(stderr, "workload_controller: threads must be >= 1\n");
        return EXIT_FAILURE;
    }

    for (i = 0; i < clients; i++) {
        pid_t pid;

        snprintf(client_out[i], sizeof client_out[i], "%s.client%d.jsonl",
                 (out_path != NULL) ? out_path : "workload", i);

        pid = fork();
        if (pid == -1) {
            fprintf(stderr, "workload_controller: fork failed: %s\n", strerror(errno));
            /* Wait for the children already started. */
            clients = i;
            break;
        }
        if (pid == 0) {
            char cbuf[16], tbuf[16], nbuf[16], bbuf[32];
            snprintf(cbuf, sizeof cbuf, "%d", i);
            snprintf(tbuf, sizeof tbuf, "%d", threads);
            snprintf(nbuf, sizeof nbuf, "%d", requests);
            snprintf(bbuf, sizeof bbuf, "%ld", budget);
            execlp(client_bin, client_bin,
                   "-c", cbuf, "-t", tbuf, "-n", nbuf, "-b", bbuf,
                   "-o", client_out[i], (char *)NULL);
            fprintf(stderr, "workload_controller: exec %s failed: %s\n",
                    client_bin, strerror(errno));
            _exit(127);
        }
        pids[i] = pid;
    }

    /* Wait for every client. */
    for (i = 0; i < clients; i++) {
        int status = 0;
        if (waitpid(pids[i], &status, 0) == -1) {
            fprintf(stderr, "workload_controller: waitpid failed: %s\n", strerror(errno));
            return EXIT_FAILURE;
        }
        if (!WIFEXITED(status) || WEXITSTATUS(status) != 0) {
            fprintf(stderr, "workload_controller: client %d failed (status %d)\n",
                    i, status);
            return EXIT_FAILURE;
        }
    }

    /* Merge the per-client measurement files into one workload result file. */
    if (out_path != NULL) {
        FILE *merged = fopen(out_path, "w");
        if (merged == NULL) {
            fprintf(stderr, "workload_controller: cannot write %s: %s\n",
                    out_path, strerror(errno));
            return EXIT_FAILURE;
        }
        for (i = 0; i < clients; i++) {
            FILE *in = fopen(client_out[i], "r");
            char buf[4096];
            size_t n;
            if (in == NULL) {
                continue;
            }
            while ((n = fread(buf, 1, sizeof buf, in)) > 0) {
                fwrite(buf, 1, n, merged);
            }
            fclose(in);
            remove(client_out[i]);
        }
        fclose(merged);
    }

    printf("workload: clients=%d threads/client=%d requests/thread=%d "
           "outstanding_requests=%d budget_ns=%ld\n",
           clients, threads, requests, clients * threads, budget);
    return EXIT_SUCCESS;
}
