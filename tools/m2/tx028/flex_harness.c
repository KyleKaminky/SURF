/* Offline bit/pulse adapter for the unmodified rtl_433 flex decoder.
 * No receiver, IQ input, RF transmission, or production integration.
 */
#include "decoder.h"
#include "pulse_slicer.h"
#include <stdlib.h>

extern r_device const flex_decoder;

static void emit(r_device *decoder, data_t *data)
{
    (void)decoder;
    char output[4096];
    size_t length = data_print_jsons(data, output, sizeof(output));
    if (length >= sizeof(output)) {
        data_free(data);
        exit(2);
    }
    puts(output);
    data_free(data);
}

int main(int argc, char **argv)
{
    if ((argc != 3 && argc != 4) || strlen(argv[1]) > 4096 || strlen(argv[2]) > 4096)
        return 2;
    if (argc == 4 && strcmp(argv[2], "--pulses") != 0)
        return 2;
    r_device *decoder = flex_decoder.create_fn(argv[1]);
    if (!decoder)
        return 2;
    decoder->output_fn = emit;
    int result;
    if (argc == 3) {
        bitbuffer_t bits = {0};
        bitbuffer_parse(&bits, argv[2]);
        result = decoder->decode_fn(decoder, &bits);
    }
    else {
        /* Fixture durations are integer microseconds, represented as samples
         * at 1 MHz. This is an offline time scale, not a receiver sample rate.
         */
        pulse_data_t pulses = {0};
        pulses.sample_rate = 1000000;
        FILE *input = fopen(argv[3], "r");
        if (!input)
            return 2;
        int mark, space, count;
        while ((count = fscanf(input, "%d %d", &mark, &space)) == 2) {
            if (pulses.num_pulses >= 512 || mark < 1 || mark > 100000
                    || space < 1 || space > 100000) {
                fclose(input);
                return 2;
            }
            pulses.pulse[pulses.num_pulses] = mark;
            pulses.gap[pulses.num_pulses++] = space;
        }
        fclose(input);
        if (count != EOF || pulses.num_pulses == 0)
            return 2;
        result = pulse_slicer_pwm(&pulses, decoder);
    }
    free(decoder->decode_ctx);
    free(decoder);
    return result > 0 ? 0 : 1;
}
