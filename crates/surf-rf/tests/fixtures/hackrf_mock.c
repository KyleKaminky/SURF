/* Test-only ABI double: predictable IQ, quiet streaming, or disconnection.
 * Not linked into the application and never accesses USB. */
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <pthread.h>
#include <stdatomic.h>
#include <unistd.h>

typedef struct {
    void *device;
    uint8_t *buffer;
    int buffer_length;
    int valid_length;
    void *rx_ctx;
    void *tx_ctx;
} transfer;

typedef int (*callback_fn)(transfer *);
static atomic_int running;
static pthread_t worker;
static int started;
static int device;
static callback_fn callback;
static void *context;

static void record(const char *message) {
    const char *path = getenv("SURF_TEST_LIFECYCLE");
    if (!path) return;
    FILE *file = fopen(path, "a");
    if (file) { fprintf(file, "%s\n", message); fclose(file); }
}

int hackrf_init(void) { record("init"); return 0; }
int hackrf_exit(void) { record("exit"); return 0; }
int hackrf_open(void **out) { *out = &device; record("open"); return 0; }
int hackrf_set_sample_rate(void *d, double rate) { (void)d; (void)rate; return 0; }
int hackrf_set_freq(void *d, uint64_t freq) { (void)d; (void)freq; return 0; }
int hackrf_set_lna_gain(void *d, uint32_t gain) { (void)d; (void)gain; return 0; }
int hackrf_set_vga_gain(void *d, uint32_t gain) { (void)d; (void)gain; return 0; }
int hackrf_set_amp_enable(void *d, uint8_t enable) { (void)d; (void)enable; return 0; }
int hackrf_set_baseband_filter_bandwidth(void *d, uint32_t width) { (void)d; (void)width; return 0; }
uint32_t hackrf_compute_baseband_filter_bw_round_down_lt(uint32_t width) { return width; }
int hackrf_is_streaming(void *d) { (void)d; return atomic_load(&running); }

static void *produce(void *unused) {
    (void)unused;
    const char *mode = getenv("SURF_TEST_RX_MODE");
    const int paced = mode && strcmp(mode, "paced-tone") == 0;
    /* Long lifecycle tests need scheduling headroom, not a throughput stress test.
     * Larger, slower transfers leave up to eight blocks of worker slack. */
    uint8_t bytes[262144];
    const int samples = paced ? 131072 : 2048;
    const int8_t i_values[] = {64, 0, -64, 0};
    const int8_t q_values[] = {0, 64, 0, -64};
    for (int i = 0; i < samples; i++) {
        bytes[i * 2] = (uint8_t)i_values[i % 4];
        bytes[i * 2 + 1] = (uint8_t)q_values[i % 4];
    }
    transfer t = {&device, bytes, samples * 2, samples * 2, context, NULL};
    while (atomic_load(&running)) {
        if (mode && strcmp(mode, "disconnect") == 0) { atomic_store(&running, 0); break; }
        if (!mode || strcmp(mode, "quiet") != 0) {
            if (callback(&t)) { atomic_store(&running, 0); break; }
        }
        usleep(paced ? 100000 : 1000);
    }
    return NULL;
}

int hackrf_start_rx(void *d, callback_fn cb, void *ctx) {
    (void)d;
    callback = cb;
    context = ctx;
    atomic_store(&running, 1);
    if (pthread_create(&worker, NULL, produce, NULL)) return -999;
    started = 1;
    record("start");
    return 0;
}

int hackrf_stop_rx(void *d) {
    (void)d;
    atomic_store(&running, 0);
    if (started) { pthread_join(worker, NULL); started = 0; }
    record("stop");
    return 0;
}

int hackrf_close(void *d) { (void)d; record("close"); return 0; }
