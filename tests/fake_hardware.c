/*
 * A Raspberry Pi made of ordinary memory, for the tests.
 *
 * It takes the place of rpihw.c and of the kernel: the compiler flags in
 * conftest.py send usleep, open, ioctl, mmap, munmap, mknod, clock_gettime,
 * malloc, calloc and free here. /dev/mem and the mailbox hand out memfd pages
 * that are really mapped and unmapped, so the library crashes if it uses them
 * after unmapping them.
 *
 * The hardware "runs" whenever the library sleeps, and right after it starts a
 * transfer (it reads the time then). A transfer only advances while its
 * peripheral and that peripheral's clock are on.
 */

#undef usleep
#undef open
#undef ioctl
#undef mmap
#undef munmap
#undef mknod
#undef clock_gettime
#undef malloc
#undef calloc
#undef free

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/spi/spidev.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "clk.h"
#include "dma.h"
#include "mailbox.h"
#include "pcm.h"
#include "pwm.h"
#include "rpihw.h"

#define REGIONS      16
#define DMA_CHANNELS 16
#define PAGE         4096u
#define LIVE_MAPS    256
#define PERMAP_PCM   2
#define PERMAP_PWM   5
#define BLOCK_SPACE  0x01000000u /* between the physical addresses of two blocks */
#define VC_MASK      0xC0000000u

/* Memory with a physical address: a register page or a mailbox block. */
typedef struct {
    uint32_t phys;
    size_t size;
    int fd;
    uint8_t *mem; /* the hardware's own view, NULL for a free slot */
} region_t;

typedef struct {
    int running;
    int peripheral; /* the DREQ that paces it */
    int fed;        /* that peripheral was taking data at the last look */
    uint64_t left, seen;
    const uint8_t *source;
    uint8_t *sent;
    size_t size;
} transfer_t;

/* A mapping the library holds. A reset starts a new generation. */
typedef struct {
    void *addr;
    size_t length;
    int generation;
} map_t;

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static region_t pages[REGIONS];
static region_t blocks[REGIONS];
static transfer_t transfers[DMA_CHANNELS];
static map_t live[LIVE_MAPS];
static rpi_hw_t board;
static const char *failing = "";
static int mmap_left, malloc_left, generation, bad_unmaps, allocated, heap, frames, torn, mixed;
static unsigned dma_errors; /* a bit for each DMA channel */
static unsigned frame_time_us;
static uint8_t *last_frame;
static size_t last_size;

static int fails(const char *step)
{
    return strcmp(failing, step) == 0;
}

static uint64_t now_us(void)
{
    struct timespec t;

    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000 + t.tv_nsec / 1000;
}

static int new_region(region_t *region, uint32_t phys, size_t size)
{
    region->fd = memfd_create("fake-hardware", MFD_CLOEXEC);
    if (region->fd < 0 || ftruncate(region->fd, size)) {
        return -1;
    }
    region->mem = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, region->fd, 0);
    if (region->mem == MAP_FAILED) {
        region->mem = NULL;
        return -1;
    }
    region->phys = phys;
    region->size = size;
    return 0;
}

static void drop_region(region_t *region)
{
    if (region->mem) {
        munmap(region->mem, region->size);
        close(region->fd);
        region->mem = NULL;
    }
}

static region_t *find(region_t *regions, uint32_t phys)
{
    for (int i = 0; i < REGIONS; i++) {
        region_t *region = &regions[i];

        if (region->mem && phys >= region->phys && phys - region->phys < region->size) {
            return region;
        }
    }
    return NULL;
}

static uint8_t *dma_memory(uint32_t bus_addr)
{
    region_t *block = find(blocks, bus_addr & ~VC_MASK);

    return block ? block->mem + ((bus_addr & ~VC_MASK) - block->phys) : NULL;
}

static uint32_t *reg(uint32_t offset)
{
    uint32_t phys = board.periph_base + offset;
    region_t *page = find(pages, phys);

    return page ? (uint32_t *)(page->mem + (phys - page->phys)) : NULL;
}

static void keep_frame(const uint8_t *data, size_t size)
{
    free(last_frame);
    last_frame = malloc(size);
    memcpy(last_frame, data, size);
    last_size = size;
    frames++;
}

static int clock_runs(uint32_t offset)
{
    uint32_t *ctl = reg(offset);
    uint32_t value = ctl ? __atomic_load_n(ctl, __ATOMIC_ACQUIRE) : 0;

    return (value & CM_CLK_CTL_BUSY) && !(value & CM_CLK_CTL_KILL);
}

/* Whether a peripheral is taking data from its DMA. */
static int takes_data(int peripheral)
{
    if (peripheral == PERMAP_PWM) {
        volatile pwm_t *pwm = (volatile pwm_t *)reg(PWM_OFFSET);

        return pwm && (pwm->ctl & (RPI_PWM_CTL_PWEN1 | RPI_PWM_CTL_PWEN2)) &&
               clock_runs(CM_PWM_OFFSET);
    }
    if (peripheral == PERMAP_PCM) {
        volatile pcm_t *pcm = (volatile pcm_t *)reg(PCM_OFFSET);

        return pcm && (pcm->cs & RPI_PCM_CS_EN) && clock_runs(CM_PCM_OFFSET);
    }
    return 0;
}

static void start_transfer(transfer_t *transfer, const dma_cb_t *cb)
{
    transfer->peripheral = (cb->ti >> 16) & 0x1f;
    for (int i = 0; i < DMA_CHANNELS; i++) {
        if (transfers[i].running && transfers[i].peripheral == transfer->peripheral) {
            mixed++; /* two transfers into one FIFO */
        }
    }
    transfer->source = dma_memory(cb->source_ad);
    transfer->size = cb->txfr_len;
    free(transfer->sent);
    transfer->sent = malloc(transfer->size);
    memcpy(transfer->sent, transfer->source, transfer->size);
    transfer->left = frame_time_us;
    transfer->seen = now_us();
    transfer->fed = takes_data(transfer->peripheral);
    transfer->running = 1;
}

static void advance(transfer_t *transfer, volatile dma_t *dma)
{
    uint64_t now = now_us();
    uint64_t passed = now - transfer->seen;
    int fed = takes_data(transfer->peripheral);

    transfer->seen = now;
    if (fed) {
        transfer->left -= passed < transfer->left ? passed : transfer->left;
    } else if (transfer->fed) {
        torn++; /* the clock or the peripheral stopped under it */
    }
    transfer->fed = fed;

    if (fed && !transfer->left) {
        if (memcmp(transfer->source, transfer->sent, transfer->size)) {
            torn++; /* rewritten while it went out */
        }
        keep_frame(transfer->sent, transfer->size);
        transfer->running = 0;
        __atomic_fetch_and(&dma->cs, ~(uint32_t)RPI_DMA_CS_ACTIVE, __ATOMIC_ACQ_REL);
    }
}

static void tick_dma(int number)
{
    transfer_t *transfer = &transfers[number];
    volatile dma_t *dma = (volatile dma_t *)reg(dmanum_to_offset(number));

    if (!dma) {
        return;
    }

    uint32_t cs = __atomic_load_n(&dma->cs, __ATOMIC_ACQUIRE);

    if ((dma_errors & (1u << number)) && (cs & RPI_DMA_CS_ACTIVE)) {
        /* An error stops the DMA. */
        __atomic_fetch_or(&dma->cs, RPI_DMA_CS_ERROR, __ATOMIC_ACQ_REL);
        transfer->running = 0;
    } else if (transfer->running) {
        if (!(cs & RPI_DMA_CS_ACTIVE) || !dma_memory(dma->conblk_ad)) {
            torn++; /* reset, or its memory freed, before it ended */
            transfer->running = 0;
        } else {
            advance(transfer, dma);
        }
    } else if ((cs & RPI_DMA_CS_ACTIVE) && !(cs & RPI_DMA_CS_ERROR)) {
        const dma_cb_t *cb = (const dma_cb_t *)dma_memory(dma->conblk_ad);

        if (cb && dma_memory(cb->source_ad)) {
            start_transfer(transfer, cb);
        }
    }
}

static void tick_clock(uint32_t offset)
{
    uint32_t *ctl = reg(offset);

    if (!ctl) {
        return;
    }
    if (__atomic_load_n(ctl, __ATOMIC_ACQUIRE) & CM_CLK_CTL_KILL) {
        __atomic_fetch_and(ctl, ~(uint32_t)CM_CLK_CTL_BUSY, __ATOMIC_ACQ_REL);
    } else if (__atomic_load_n(ctl, __ATOMIC_ACQUIRE) & CM_CLK_CTL_ENAB) {
        __atomic_fetch_or(ctl, CM_CLK_CTL_BUSY, __ATOMIC_ACQ_REL);
    }
}

static void tick(void)
{
    pthread_mutex_lock(&lock);
    tick_clock(CM_PWM_OFFSET);
    tick_clock(CM_PCM_OFFSET);

    uint32_t *pcm_cs = reg(PCM_OFFSET);
    if (pcm_cs) {
        __atomic_fetch_or(pcm_cs, RPI_PCM_CS_TXE, __ATOMIC_ACQ_REL);
    }

    for (int i = 0; i < DMA_CHANNELS; i++) {
        tick_dma(i);
    }
    pthread_mutex_unlock(&lock);
}

/* What the library calls. */

int fake_usleep(useconds_t us)
{
    struct timespec t = { .tv_sec = us / 1000000, .tv_nsec = (long)(us % 1000000) * 1000 };

    nanosleep(&t, NULL);
    tick();
    return 0;
}

int fake_clock_gettime(clockid_t clock, struct timespec *t)
{
    /* The library uses this clock only, and first right after starting a transfer. */
    if (clock == CLOCK_MONOTONIC_RAW) {
        tick();
    }
    return clock_gettime(clock, t);
}

static void free_block(unsigned handle)
{
    if (handle >= 1 && handle <= REGIONS && blocks[handle - 1].mem) {
        drop_region(&blocks[handle - 1]);
        allocated--;
    }
}

static unsigned new_block(unsigned size)
{
    if (fails("mem_alloc") || size > BLOCK_SPACE) {
        return 0;
    }
    for (int i = 0; i < REGIONS; i++) {
        if (!blocks[i].mem && !new_region(&blocks[i], BLOCK_SPACE * (i + 1), size)) {
            allocated++;
            return i + 1;
        }
    }
    return 0;
}

/* The mailbox property interface: a tag in p[2], the value and the answer in p[5]. */
static int mailbox(uint32_t *p)
{
    unsigned value = p[5];

    pthread_mutex_lock(&lock);
    switch (p[2]) {
    case 0x3000c: /* allocate */
        p[5] = new_block(value);
        break;
    case 0x3000d: /* lock */
        p[5] = fails("mem_lock") || value < 1 || value > REGIONS
                   ? ~0u
                   : board.videocore_base | blocks[value - 1].phys;
        break;
    case 0x3000e: /* unlock */
        p[5] = 0;
        break;
    case 0x3000f: /* free */
        free_block(value);
        p[5] = 0;
        break;
    }
    pthread_mutex_unlock(&lock);
    return 0;
}

/* The device files are /dev/null underneath, so that they are real descriptors. */
int fake_open(const char *path, int flags, ...)
{
    const char *step = NULL;

    if (strcmp(path, "/dev/mem") == 0) {
        step = "mem_open";
    } else if (strcmp(path, "/dev/gpiomem") == 0) {
        step = "gpiomem_open";
    } else if (strcmp(path, "/dev/vcio") == 0) {
        step = "mbox_open";
    } else if (strncmp(path, "/dev/spidev", 11) == 0) {
        step = "spi_open";
    }
    if (!step) {
        return open(path, flags);
    }
    if (fails(step)) {
        errno = EACCES;
        return -1;
    }
    return open("/dev/null", O_RDWR);
}

/* What mbox_open tries when /dev/vcio fails. */
int fake_mknod(const char *path, mode_t mode, dev_t device)
{
    (void)path;
    (void)mode;
    (void)device;
    errno = EPERM;
    return -1;
}

int fake_ioctl(int fd, unsigned long request, ...)
{
    va_list args;

    va_start(args, request);
    void *arg = va_arg(args, void *);
    va_end(args);

    if (fcntl(fd, F_GETFD) < 0) {
        return -1;
    }
    if (request == IOCTL_MBOX_PROPERTY) {
        return mailbox(arg);
    }
    if (request == SPI_IOC_MESSAGE(1)) {
        const struct spi_ioc_transfer *transfer = arg;

        if (fails("spi_message")) {
            return -1;
        }
        pthread_mutex_lock(&lock);
        keep_frame((const uint8_t *)(uintptr_t)transfer->tx_buf, transfer->len);
        pthread_mutex_unlock(&lock);
        return transfer->len;
    }
    if (_IOC_TYPE(request) == SPI_IOC_MAGIC) {
        return fails("spi_ioctl") ? -1 : 0;
    }
    return ioctl(fd, request, arg);
}

/* Physical memory: the offset is the physical address. */
void *fake_mmap(void *addr, size_t length, int prot, int flags, int fd, off_t offset)
{
    uint32_t phys = (uint32_t)offset;
    void *mapped = MAP_FAILED;

    (void)addr;
    if (fcntl(fd, F_GETFD) < 0) {
        return MAP_FAILED;
    }
    pthread_mutex_lock(&lock);
    if (mmap_left > 0 && --mmap_left == 0) {
        errno = ENOMEM;
        goto done;
    }

    region_t *region = find(blocks, phys);
    if (!region) {
        region = find(pages, phys);
    }
    for (int i = 0; i < REGIONS && !region; i++) {
        if (!pages[i].mem && !new_region(&pages[i], phys & ~(PAGE - 1), PAGE)) {
            region = &pages[i];
        }
    }
    for (int i = 0; region && i < LIVE_MAPS; i++) {
        if (!live[i].addr) {
            mapped = mmap(NULL, length, prot, flags, region->fd, phys - region->phys);
            if (mapped != MAP_FAILED) {
                live[i] = (map_t){ mapped, length, generation };
            }
            break;
        }
    }
done:
    pthread_mutex_unlock(&lock);
    return mapped;
}

/* Only a whole mapping of ours is unmapped. Anything else is counted. */
int fake_munmap(void *addr, size_t length)
{
    int result = -1;

    pthread_mutex_lock(&lock);
    for (int i = 0; i < LIVE_MAPS && result; i++) {
        if (live[i].addr && live[i].addr == addr && live[i].length == length) {
            live[i].addr = NULL;
            result = munmap(addr, length);
        }
    }
    if (result) {
        bad_unmaps++;
        errno = EINVAL;
    }
    pthread_mutex_unlock(&lock);
    return result;
}

static void *counted(void *block)
{
    if (block) {
        __atomic_add_fetch(&heap, 1, __ATOMIC_SEQ_CST);
    }
    return block;
}

static int allocation_fails(void)
{
    return __atomic_load_n(&malloc_left, __ATOMIC_SEQ_CST) > 0 &&
           __atomic_sub_fetch(&malloc_left, 1, __ATOMIC_SEQ_CST) == 0;
}

void *fake_malloc(size_t size)
{
    return allocation_fails() ? NULL : counted(malloc(size));
}

void *fake_calloc(size_t count, size_t size)
{
    return allocation_fails() ? NULL : counted(calloc(count, size));
}

void fake_free(void *block)
{
    if (block) {
        __atomic_sub_fetch(&heap, 1, __ATOMIC_SEQ_CST);
    }
    free(block);
}

/* In place of rpihw.c. */

const rpi_hw_t *rpi_hw_detect(void)
{
    return board.type ? &board : NULL;
}

/* A fork with the fake's lock held would leave the child unable to tick. */

static void lock_fake(void) { pthread_mutex_lock(&lock); }
static void unlock_fake(void) { pthread_mutex_unlock(&lock); }

__attribute__((constructor)) static void register_fork_handlers(void)
{
    pthread_atfork(lock_fake, unlock_fake, unlock_fake);
}

/* What the tests call. */

void fake_board(int type)
{
    static const rpi_hw_t boards[] = {
        [RPI_HWVER_TYPE_PI1] = { RPI_HWVER_TYPE_PI1, 0x900092, 0x20000000, 0x40000000, "Zero" },
        [RPI_HWVER_TYPE_PI2] = { RPI_HWVER_TYPE_PI2, 0xa02082, 0x3f000000, 0xc0000000, "Pi 3" },
        [RPI_HWVER_TYPE_PI4] = { RPI_HWVER_TYPE_PI4, 0xc03111, 0xfe000000, 0xc0000000, "Pi 4" },
    };

    board = boards[type];
}

void fake_reset(void)
{
    pthread_mutex_lock(&lock);
    /* A strip a failed test left behind must still be able to close. */
    for (int i = 0; i < DMA_CHANNELS; i++) {
        volatile dma_t *dma = (volatile dma_t *)reg(dmanum_to_offset(i));

        if (dma) {
            __atomic_fetch_and(&dma->cs, ~(uint32_t)RPI_DMA_CS_ACTIVE, __ATOMIC_ACQ_REL);
        }
    }
    for (int i = 0; i < REGIONS; i++) {
        drop_region(&pages[i]);
        drop_region(&blocks[i]);
    }
    for (int i = 0; i < DMA_CHANNELS; i++) {
        free(transfers[i].sent);
        memset(&transfers[i], 0, sizeof(transfers[i]));
    }
    free(last_frame);
    last_frame = NULL;
    last_size = 0;
    failing = "";
    generation++;
    mmap_left = malloc_left = bad_unmaps = allocated = frames = torn = mixed = 0;
    dma_errors = 0;
    frame_time_us = 1000;
    fake_board(RPI_HWVER_TYPE_PI2);
    pthread_mutex_unlock(&lock);
}

void fake_fail(const char *step)
{
    static char name[32];

    strncpy(name, step, sizeof(name) - 1);
    failing = name;
}

void fake_fail_mmap(int nth) { mmap_left = nth; }
void fake_fail_malloc(int nth) { __atomic_store_n(&malloc_left, nth, __ATOMIC_SEQ_CST); }
void fake_frame_time(unsigned us) { frame_time_us = us; }
void fake_dma_error(unsigned channels) { dma_errors = channels; }
int fake_mailbox_blocks(void) { return allocated; }
int fake_heap_blocks(void) { return __atomic_load_n(&heap, __ATOMIC_SEQ_CST); }
int fake_frames(void) { return frames; }
int fake_torn_frames(void) { return torn; }
int fake_mixed_frames(void) { return mixed; }
int fake_bad_unmaps(void) { return bad_unmaps; }

int fake_maps(void)
{
    int count = 0;

    for (int i = 0; i < LIVE_MAPS; i++) {
        count += live[i].addr && live[i].generation == generation;
    }
    return count;
}

int fake_frame(uint8_t *out, int size)
{
    pthread_mutex_lock(&lock);
    int length = (int)last_size < size ? (int)last_size : size;
    if (length) {
        memcpy(out, last_frame, length);
    }
    pthread_mutex_unlock(&lock);
    return length;
}
