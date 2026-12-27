/*
 * A small C interface to the rpi_ws281x library, made for ctypes.
 *
 * It includes ws2811.c, to see the private device struct, to clean up after a
 * failed ws2811_init and to close a strip without stopping a shared clock.
 * A strip begins once; NEW -> BEGUN -> CLOSED.
 *
 * Locks are taken in this order: strip, peripheral, library.
 */

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#include "mailbox.h"

/*
 * The shim maps and unmaps in place of mailbox.c. Its unmapmem cuts the address
 * to 32 bits, so on a 64-bit system nothing is released, or something else is.
 * Its mapmem leaves /dev/mem open when mmap fails.
 *
 * ws2811_init can also fail with some registers still mapped, after it has freed
 * the struct that held them. So the maps of an init are noted here; only that is
 * guarded, by library_lock.
 */
static struct {
    void *addr;
    unsigned size;
} maps[8];

static void *noted_mapmem(unsigned base, unsigned size, const char *mem_dev)
{
    unsigned offset = base % getpagesize();
    int fd = open(mem_dev, O_RDWR | O_SYNC);

    if (fd < 0) {
        perror("Can't open /dev/mem");
        return NULL;
    }
    char *mem = mmap(NULL, offset + size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, base - offset);
    if (mem == MAP_FAILED) {
        perror("mmap error");
    }
    close(fd);
    if (mem == MAP_FAILED) {
        return NULL;
    }

    for (size_t i = 0; i < sizeof(maps) / sizeof(maps[0]); i++) {
        if (!maps[i].addr) {
            maps[i].addr = mem + offset;
            maps[i].size = size;
            break;
        }
    }
    return mem + offset;
}

static void *noted_unmapmem(void *addr, unsigned size)
{
    for (size_t i = 0; i < sizeof(maps) / sizeof(maps[0]); i++) {
        if (maps[i].addr == addr) {
            maps[i].addr = NULL;
        }
    }
    /* The library unmaps NULL when it never got as far as mapping. */
    if (addr) {
        unsigned offset = (uintptr_t)addr % getpagesize();

        if (munmap((char *)addr - offset, offset + size)) {
            perror("munmap error");
        }
    }
    return NULL;
}

#define mapmem noted_mapmem
#define unmapmem noted_unmapmem
#include "ws2811.c"
#undef mapmem
#undef unmapmem

#define RPIWS_API __attribute__((visibility("default")))

#define RPIWS_NOT_BEGUN -100
#define RPIWS_CLOSED    -101
#define RPIWS_INVALID   -102

#define MAX_LEDS   1000000
#define GAMMA_SIZE 256

enum { NEW, BEGUN, CLOSED };

typedef struct rpiws_strip {
    ws2811_t ws;
    pthread_mutex_t lock;
    int state;
    /*
     * The caller's LED memory. It lives as long as the strip, so a view of it
     * stays good after fini, which frees the library's own buffers.
     */
    uint32_t *leds[RPI_PWM_CHANNELS];
    int count[RPI_PWM_CHANNELS];
    /*
     * Never handed to the library: it zeroes channel 1 for PCM and SPI, which
     * would lose the table. It makes its own, and ours is copied into that.
     */
    uint8_t gamma[RPI_PWM_CHANNELS][GAMMA_SIZE];
    struct peripheral *peripheral; /* set once it has begun */
    pid_t pid;                     /* of the process that made it */
} rpiws_strip;

/*
 * Every PWM strip feeds one FIFO from one clock, whatever its pin and DMA
 * channel, and so does every PCM strip. Their frames take turns, and the clock
 * stops only with the last of them: a DMA whose clock stopped never ends.
 * SPI is one device too.
 */
static struct peripheral {
    pthread_mutex_t lock;
    int users;             /* strips that have begun on it */
    rpiws_strip *last;     /* the one that sent last, while it has begun */
    struct timespec ready; /* when the strips can take the next frame */
} peripherals[SPI + 1] = {
    [0 ... SPI] = { .lock = PTHREAD_MUTEX_INITIALIZER },
};

/*
 * The library has other shared state (registers, static variables) and no
 * locking. ws2811_render waits for its DMA channel under this lock, so strips
 * of different peripherals on one DMA channel take turns too. An SPI frame is
 * sent under it, so every other strip waits that long.
 */
static pthread_mutex_t library_lock = PTHREAD_MUTEX_INITIALIZER;

/* The driver mode ws2811_init will choose, to know which strips share it. */
static int mode_of(const ws2811_t *ws)
{
    if (!ws->channel[0].count && ws->channel[1].count) {
        return PWM; /* channel 1 alone */
    }
    switch (ws->channel[0].gpionum) {
    case 10:
        return SPI;
    case 21:
    case 31:
        return PCM;
    default:
        return PWM;
    }
}

/*
 * Wait for the frame the peripheral is sending, whichever strip sent it. Needs
 * the peripheral's lock, which also keeps that strip from closing. Another
 * strip's DMA error is not this one's.
 */
static int wait_for_last(const rpiws_strip *strip, const struct peripheral *peripheral)
{
    if (!peripheral->last) {
        return 0;
    }
    int code = ws2811_wait(&peripheral->last->ws);
    return peripheral->last == strip ? code : 0;
}

static int has_channel(int channel)
{
    return channel >= 0 && channel < RPI_PWM_CHANNELS;
}

/* 0 if the strip has begun, otherwise why it can't be used. */
static int usable(const rpiws_strip *strip)
{
    if (strip->state == BEGUN) {
        return 0;
    }
    return strip->state == NEW ? RPIWS_NOT_BEGUN : RPIWS_CLOSED;
}

RPIWS_API rpiws_strip *rpiws_create(uint32_t freq_hz, int dma)
{
    rpiws_strip *strip = calloc(1, sizeof(*strip));

    if (!strip) {
        return NULL;
    }
    pthread_mutex_init(&strip->lock, NULL);
    strip->pid = getpid();
    strip->ws.freq = freq_hz;
    strip->ws.dmanum = dma;
    for (int c = 0; c < RPI_PWM_CHANNELS; c++) {
        for (int value = 0; value < GAMMA_SIZE; value++) {
            strip->gamma[c][value] = value;
        }
    }
    return strip;
}

RPIWS_API int rpiws_configure(rpiws_strip *strip, int channel, int gpio, int invert, int count,
                              int strip_type, int brightness, const uint8_t gamma[GAMMA_SIZE])
{
    int code = 0;

    pthread_mutex_lock(&strip->lock);
    /* The library doesn't check the count, and allocates and loops by it. */
    if (strip->state != NEW || !has_channel(channel) || strip->leds[channel] || count < 0 ||
        count > MAX_LEDS || brightness < 0 || brightness > 255) {
        code = strip->state == CLOSED ? RPIWS_CLOSED : RPIWS_INVALID;
    } else if (count && !(strip->leds[channel] = calloc(count, sizeof(uint32_t)))) {
        code = WS2811_ERROR_OUT_OF_MEMORY;
    } else {
        ws2811_channel_t *settings = &strip->ws.channel[channel];

        settings->gpionum = gpio;
        settings->invert = invert;
        settings->count = count;
        settings->strip_type = strip_type;
        settings->brightness = brightness;
        strip->count[channel] = count;
        memcpy(strip->gamma[channel], gamma, GAMMA_SIZE);
    }
    pthread_mutex_unlock(&strip->lock);
    return code;
}

static void copy_gamma(rpiws_strip *strip, int channel)
{
    /* SPI leaves channel 1 without a table. */
    if (strip->ws.channel[channel].gamma) {
        memcpy(strip->ws.channel[channel].gamma, strip->gamma[channel], GAMMA_SIZE);
    }
}

/*
 * Release what a failed ws2811_init left. Some of its error exits clean up and
 * some keep the device struct, with a mailbox handle that ws2811_cleanup would
 * misread: 0, before the mailbox was opened, would close standard input.
 */
static void discard_failed_init(ws2811_t *ws, ws2811_return_t code)
{
    ws2811_device_t *device = ws->device;

    if (device) {
        videocore_mbox_t *mbox = &device->mbox;

        switch (code) {
        case WS2811_ERROR_ILLEGAL_GPIO:
        case WS2811_ERROR_SPI_SETUP:
            mbox->handle = -1;
            break;
        case WS2811_ERROR_MEM_LOCK:
            /* The library frees the wrong number here. */
            mem_free(mbox->handle, mbox->mem_ref);
            /* fall through */
        case WS2811_ERROR_OUT_OF_MEMORY:
            /* No memory to unmap or free, only the handle to close. */
            mbox_close(mbox->handle);
            mbox->handle = -1;
            break;
        default:
            break;
        }
        ws2811_cleanup(ws);
    }

    for (size_t i = 0; i < sizeof(maps) / sizeof(maps[0]); i++) {
        if (maps[i].addr) {
            noted_unmapmem(maps[i].addr, maps[i].size);
        }
    }
}

RPIWS_API int rpiws_init(rpiws_strip *strip)
{
    int code;

    pthread_mutex_lock(&strip->lock);
    if (strip->state != NEW) {
        code = strip->state == CLOSED ? RPIWS_CLOSED : RPIWS_INVALID;
    } else if (strip->ws.freq == 0 || strip->ws.dmanum < 0) {
        /* The library divides by the one and indexes with the other. */
        code = RPIWS_INVALID;
        strip->state = CLOSED;
    } else {
        struct peripheral *peripheral = &peripherals[mode_of(&strip->ws)];

        /* ws2811_init restarts the clock, which must not happen under a frame. */
        pthread_mutex_lock(&peripheral->lock);
        wait_for_last(strip, peripheral);
        pthread_mutex_lock(&library_lock);
        /* It also resets the DMA channel, which another peripheral may use. */
        for (int p = 0; p <= SPI; p++) {
            rpiws_strip *last = peripherals[p].last;

            if (last && last->ws.dmanum == strip->ws.dmanum) {
                ws2811_wait(&last->ws);
            }
        }
        memset(maps, 0, sizeof(maps));
        code = ws2811_init(&strip->ws);
        if (code == WS2811_SUCCESS) {
            for (int c = 0; c < RPI_PWM_CHANNELS; c++) {
                copy_gamma(strip, c);
            }
            strip->state = BEGUN;
            strip->peripheral = peripheral;
            peripheral->users++;
        } else {
            discard_failed_init(&strip->ws, code);
            strip->state = CLOSED;
        }
        pthread_mutex_unlock(&library_lock);
        pthread_mutex_unlock(&peripheral->lock);
    }
    pthread_mutex_unlock(&strip->lock);
    return code;
}

static void sleep_until(const struct timespec *when)
{
    /* A signal wakes it early. */
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, when, NULL) == EINTR) {
    }
}

static void set_ready_time(struct timespec *ready, uint64_t microseconds_from_now)
{
    struct timespec now;

    clock_gettime(CLOCK_MONOTONIC, &now);
    uint64_t nanoseconds = now.tv_nsec + microseconds_from_now * 1000;
    ready->tv_sec = now.tv_sec + nanoseconds / 1000000000;
    ready->tv_nsec = nanoseconds % 1000000000;
}

RPIWS_API int rpiws_render(rpiws_strip *strip)
{
    pthread_mutex_lock(&strip->lock);
    int code = usable(strip);
    if (!code) {
        struct peripheral *peripheral = strip->peripheral;

        pthread_mutex_lock(&peripheral->lock);
        /*
         * ws2811_render writes the DMA buffer before it waits for the last
         * frame, so wait here first. Both waits are outside the library's
         * lock, so strips of other peripherals are not held up.
         */
        code = wait_for_last(strip, peripheral);
        if (!code) {
            sleep_until(&peripheral->ready);

            pthread_mutex_lock(&library_lock);
            for (int c = 0; c < RPI_PWM_CHANNELS; c++) {
                ws2811_channel_t *channel = &strip->ws.channel[c];

                /* The library zeroes channel 1 for PCM and SPI. */
                if (channel->count) {
                    memcpy(channel->leds, strip->leds[c], channel->count * sizeof(uint32_t));
                }
            }
            /*
             * The library's own pause is timed from the last render of any
             * strip. It has been waited out above.
             */
            strip->ws.render_wait_time = 0;
            code = ws2811_render(&strip->ws);
            peripheral->last = strip;
            set_ready_time(&peripheral->ready, strip->ws.render_wait_time);
            pthread_mutex_unlock(&library_lock);
        }
        pthread_mutex_unlock(&peripheral->lock);
    }
    pthread_mutex_unlock(&strip->lock);
    return code;
}

RPIWS_API int rpiws_wait(rpiws_strip *strip)
{
    pthread_mutex_lock(&strip->lock);
    int code = usable(strip);
    if (!code) {
        code = ws2811_wait(&strip->ws);
    }
    pthread_mutex_unlock(&strip->lock);
    return code;
}

RPIWS_API int rpiws_set_brightness(rpiws_strip *strip, int channel, int brightness)
{
    pthread_mutex_lock(&strip->lock);
    int code = usable(strip);
    if (!code && (!has_channel(channel) || brightness < 0 || brightness > 255)) {
        code = RPIWS_INVALID;
    }
    if (!code) {
        strip->ws.channel[channel].brightness = brightness;
    }
    pthread_mutex_unlock(&strip->lock);
    return code;
}

RPIWS_API int rpiws_set_gamma(rpiws_strip *strip, int channel, const uint8_t gamma[GAMMA_SIZE])
{
    pthread_mutex_lock(&strip->lock);
    int code = usable(strip);
    if (!code && !has_channel(channel)) {
        code = RPIWS_INVALID;
    }
    if (!code) {
        memcpy(strip->gamma[channel], gamma, GAMMA_SIZE);
        copy_gamma(strip, channel);
    }
    pthread_mutex_unlock(&strip->lock);
    return code;
}

/* Release a begun strip. Needs all three locks. */
static void release(rpiws_strip *strip)
{
    struct peripheral *peripheral = strip->peripheral;
    ws2811_device_t *device = strip->ws.device;
    /* For SPI the buffer is from malloc, and the library doesn't free it. */
    void *spi_buffer = device->driver_mode == SPI ? (void *)device->pxl_raw : NULL;
    /* ws2811_cleanup closes the SPI device only if its descriptor is above 0. */
    int spi_on_zero = device->driver_mode == SPI && device->spi_fd == 0;

    if (peripheral->users == 1) {
        wait_for_last(strip, peripheral);
        ws2811_fini(&strip->ws);
    } else {
        /* As ws2811_fini, but the clock stays on for the other strips. */
        ws2811_wait(&strip->ws);
        unmap_registers(&strip->ws);
        ws2811_cleanup(&strip->ws);
    }
    free(spi_buffer);
    if (spi_on_zero) {
        close(0);
    }

    peripheral->users--;
    if (peripheral->last == strip) {
        peripheral->last = NULL;
    }
}

/*
 * A forked child has none of its parent's other threads, so a lock one of them
 * held stays held, and waiting for it would hang the child at its exit. There,
 * give up after 2 seconds; a thread of the child itself is done long before.
 * A timed lock goes by the wall clock, which can jump when a Pi without a clock
 * battery finds the time, so wait in slices: a jump ends only one of them.
 */
static int take(pthread_mutex_t *lock, int forked)
{
    int code = ETIMEDOUT;

    if (!forked) {
        return pthread_mutex_lock(lock);
    }
    for (int i = 0; i < 20 && code == ETIMEDOUT; i++) {
        struct timespec deadline;

        clock_gettime(CLOCK_REALTIME, &deadline);
        deadline.tv_nsec += 100 * 1000 * 1000;
        if (deadline.tv_nsec >= 1000 * 1000 * 1000) {
            deadline.tv_nsec -= 1000 * 1000 * 1000;
            deadline.tv_sec++;
        }
        code = pthread_mutex_timedlock(lock, &deadline);
    }
    return code;
}

/* 0, or -1 if a forked child had to leave the strip as it is. */
static int fini(rpiws_strip *strip)
{
    int forked = getpid() != strip->pid;
    int result = -1;

    if (take(&strip->lock, forked)) {
        return result;
    }
    if (strip->state == BEGUN) {
        struct peripheral *peripheral = strip->peripheral;

        /* The library waits too, but that wait would hold the other locks. */
        ws2811_wait(&strip->ws);
        if (take(&peripheral->lock, forked)) {
            goto unlock_strip;
        }
        if (take(&library_lock, forked)) {
            pthread_mutex_unlock(&peripheral->lock);
            goto unlock_strip;
        }
        release(strip);
        pthread_mutex_unlock(&library_lock);
        pthread_mutex_unlock(&peripheral->lock);
    }
    strip->state = CLOSED;
    result = 0;
unlock_strip:
    pthread_mutex_unlock(&strip->lock);
    return result;
}

RPIWS_API void rpiws_fini(rpiws_strip *strip)
{
    fini(strip);
}

RPIWS_API void rpiws_destroy(rpiws_strip *strip)
{
    /* A strip that could not be closed must stay: its peripheral points to it. */
    if (!strip || fini(strip)) {
        return;
    }
    pthread_mutex_destroy(&strip->lock);
    for (int c = 0; c < RPI_PWM_CHANNELS; c++) {
        free(strip->leds[c]);
    }
    free(strip);
}

RPIWS_API uint32_t *rpiws_leds(rpiws_strip *strip, int channel)
{
    return has_channel(channel) ? strip->leds[channel] : NULL;
}

RPIWS_API int rpiws_led_count(rpiws_strip *strip, int channel)
{
    return has_channel(channel) ? strip->count[channel] : 0;
}

RPIWS_API const char *rpiws_error_text(int code)
{
    switch (code) {
    case RPIWS_NOT_BEGUN:
        return "The strip has not begun";
    case RPIWS_CLOSED:
        return "The strip is closed";
    case RPIWS_INVALID:
        return "Invalid setting";
    }
    /* The library indexes its table with -code, checked at one end only. */
    return code <= 0 && code >= WS2811_ERROR_SPI_TRANSFER ? ws2811_get_return_t_str(code) : "";
}
