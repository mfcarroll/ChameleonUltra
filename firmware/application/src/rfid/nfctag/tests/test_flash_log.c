// Host tests for the flash log (flash_log.c) on a simulated flash area, and for the round entry (fm_round.c). The
// simulated flash only clears bits on a write, erases a page at a time, and runs one operation at a time, completed
// at once or when the test says.
//
//   ./test_flash_log              run the tests
//   ./test_flash_log --dump FILE  write a stream of field measurement entries for the field page's self-test

#define FLASH_LOG_HOST_TEST
#include "../flash_log.c"

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>

#include "../fm_round.h"
#include "lf_ia_trace_golden.h"

#define MAX_FLASH (192u * 1024u)

static uint8_t g_flash[MAX_FLASH];
static uint32_t g_size = MAX_FLASH;
static bool g_auto = true;  // complete each operation at once
static struct {
    bool on;
    bool erase;
    uint32_t offset, len;
    uint8_t data[PIECE_SLEEP];
} g_op;
static int g_erases, g_writes;
static uint32_t g_max_write;
static uint32_t g_cut = UINT32_MAX;  // the next write stops after this many bytes

static void sim_complete(void) {
    if (!g_op.on) {
        return;
    }
    g_op.on = false;
    if (g_op.erase) {
        memset(g_flash + g_op.offset, 0xFF, FLASH_LOG_PAGE);
        g_erases++;
    } else {
        const uint32_t n = g_op.len < g_cut ? g_op.len : g_cut;
        for (uint32_t i = 0; i < n; i++) {
            g_flash[g_op.offset + i] &= g_op.data[i];
        }
        g_cut = UINT32_MAX;
        g_writes++;
    }
    flash_log_port_done(true);
}

const uint8_t *flash_log_port_base(void) { return g_flash; }
uint32_t flash_log_port_size(void) { return g_size; }

bool flash_log_port_write(uint32_t offset, const void *src, uint32_t len) {
    assert(offset % 4 == 0 && len % 4 == 0 && len <= PIECE_SLEEP && offset + len <= g_size);
    if (g_op.on) {
        return false;
    }
    g_op.on = true;
    g_op.erase = false;
    g_op.offset = offset;
    g_op.len = len;
    g_max_write = len > g_max_write ? len : g_max_write;
    memcpy(g_op.data, src, len);
    if (g_auto) {
        sim_complete();
    }
    return true;
}

bool flash_log_port_erase_page(uint32_t offset) {
    assert(offset % FLASH_LOG_PAGE == 0 && offset < g_size);
    if (g_op.on) {
        return false;
    }
    g_op.on = true;
    g_op.erase = true;
    g_op.offset = offset;
    if (g_auto) {
        sim_complete();
    }
    return true;
}

bool flash_log_port_busy(void) { return g_op.on; }
void flash_log_port_wait(void) { sim_complete(); }

// ---- Helpers ------------------------------------------------------------------------------------------------------

#define CHECK(c)                                                                \
    do {                                                                        \
        if (!(c)) {                                                             \
            fprintf(stderr, "%s:%d: CHECK failed: %s\n", __FILE__, __LINE__, #c); \
            exit(1);                                                            \
        }                                                                       \
    } while (0)

// A power-on reset or a flash: the retained RAM is gone, the flash stays.
static void power_cycle(void) {
    sim_complete();
    memset(&m_store, 0xFF, sizeof(m_store));
    m_op = OP_NONE;
    m_op_done = false;
    m_fails = 0;
}

static void blank_flash(uint32_t size) {
    g_size = size;
    memset(g_flash, 0xFF, sizeof(g_flash));
    power_cycle();
}

static void run_quiet(int n) {
    for (int i = 0; i < n; i++) {
        flash_log_process(true);
    }
}

// The stream as a client reads it: the counts of good entries by type, and the bad runs.
typedef struct {
    int by_type[256];
    int bad;
    int total;
    uint32_t end;
} parsed_t;

static void parse_stream(parsed_t *p) {
    static uint8_t s[MAX_FLASH];
    memset(p, 0, sizeof(*p));
    uint32_t end = 0, n = 0;
    while (true) {
        const size_t got = flash_log_read(n, s + n, 4096, &end);
        if (got == 0) {
            break;
        }
        n += (uint32_t)got;
    }
    CHECK(n == end);
    p->end = end;
    uint32_t pos = 0;
    bool bad_run = false;
    while (pos < n) {
        const uint8_t *e = s + pos;
        const uint32_t len = 4u * e[2];
        if (!(pos + 8 <= n && e[0] == ENTRY_MAGIC && e[2] >= 2 && pos + len <= n && e[len - 2] == e[2] &&
              get16(e + len - 4) == crc16(e, len - 4))) {
            p->bad += !bad_run;
            bad_run = true;
            pos += 4;
            continue;
        }
        bad_run = false;
        p->by_type[e[1]]++;
        p->total++;
        pos += len;
    }
}

static int g_recovered[256];
static void count_entry(uint8_t type, const uint8_t *payload, uint32_t len) {
    (void)payload;
    (void)len;
    g_recovered[type]++;
}

static void append_n(uint8_t type, int n, uint32_t len) {
    uint8_t p[600];
    for (int i = 0; i < n; i++) {
        memset(p, (uint8_t)(i + 1), sizeof(p));
        CHECK(flash_log_append(type, p, len));
    }
}

// ---- Tests --------------------------------------------------------------------------------------------------------

static void test_fresh_and_quiet(void) {
    blank_flash(MAX_FLASH);
    CHECK(flash_log_init(count_entry));
    CHECK(m_store.state == FLASH_LOG_ERASING);
    append_n(17, 3, 16);
    flash_log_process(false);
    CHECK(m_store.state == FLASH_LOG_ERASING);  // not quiet: nothing checked
    run_quiet(2);                               // the blank pages read as erased: the start block goes in
    CHECK(m_store.state == FLASH_LOG_READY && start_valid());
    const uint32_t pending = m_store.head - m_store.saved;
    CHECK(pending > 0);
    g_writes = 0;
    g_max_write = 0;
    flash_log_process(false);  // a field: no write
    CHECK(g_writes == 0);
    flash_log_process(true);  // one piece per call
    CHECK(g_writes == 1 && g_max_write <= PIECE_QUIET);
    run_quiet(100);
    CHECK(m_store.head == m_store.saved);
    parsed_t p;
    parse_stream(&p);
    CHECK(p.by_type[FLASH_LOG_E_FIRMWARE] == 1 && p.by_type[17] == 3 && p.bad == 0);
    printf("ok fresh area, saving only while quiet, one piece per call\n");
}

static void test_one_op_at_a_time(void) {
    blank_flash(MAX_FLASH);
    flash_log_init(NULL);
    run_quiet(2);
    g_auto = false;
    append_n(16, 4, 300);
    flash_log_process(true);
    CHECK(g_op.on);
    const uint32_t saved = m_store.saved;
    flash_log_process(true);  // still busy: nothing new starts
    CHECK(m_store.saved == saved);
    sim_complete();
    flash_log_process(true);  // applies the write, then starts the next piece
    CHECK(m_store.saved == saved + PIECE_QUIET && g_op.on);
    g_auto = true;
    sim_complete();
    flash_log_save_all();
    CHECK(m_store.head == m_store.saved);
    printf("ok one operation at a time\n");
}

static void test_save_all_and_recover(void) {
    blank_flash(MAX_FLASH);
    flash_log_init(NULL);
    run_quiet(2);
    append_n(16, 10, 500);
    append_n(19, 2, 44);
    flash_log_save_all();
    CHECK(m_store.head == m_store.saved);
    const uint32_t end = m_store.saved;
    append_n(17, 1, 16);  // in RAM only: a power-on reset loses it
    power_cycle();
    memset(g_recovered, 0, sizeof(g_recovered));
    CHECK(flash_log_init(count_entry));
    CHECK(g_recovered[16] == 10 && g_recovered[19] == 2 && g_recovered[FLASH_LOG_E_FIRMWARE] == 1 &&
          g_recovered[17] == 0);
    CHECK(m_store.state == FLASH_LOG_READY && (m_store.flags & FLASH_LOG_RECOVERED) && m_store.saved == end);
    flash_log_save_all();
    parsed_t p;
    parse_stream(&p);
    CHECK(p.by_type[FLASH_LOG_E_FIRMWARE] == 2 && p.by_type[16] == 10 && p.bad == 0);
    // A start-up that keeps the RAM (a wake from sleep) recovers nothing.
    CHECK(!flash_log_init(count_entry));
    printf("ok save before sleep, recovery after a power-on reset\n");
}

// The other log's entries, as the daily wrote them, then this log's, then the daily's again.
static void test_shared_with_interactive_log(void) {
    blank_flash(MAX_FLASH);
    uint8_t *b = g_flash;
    put32(b, START_MAGIC);
    put16(b + 4, FORMAT);
    put16(b + 6, 0);
    put32(b + 8, MAX_FLASH - START_BYTES);
    put32(b + 12, 0);
    memcpy(b + START_BYTES, lf_ia_trace_golden_bin, lf_ia_trace_golden_bin_len);
    memset(g_recovered, 0, sizeof(g_recovered));
    CHECK(flash_log_init(count_entry));
    CHECK(m_store.state == FLASH_LOG_READY && m_store.saved == lf_ia_trace_golden_bin_len);
    CHECK(g_recovered[1] > 0 && g_recovered[3] > 0 && m_store.recover_bad == 0);  // its headers and commands
    append_n(16, 3, 200);
    flash_log_save_all();
    CHECK(memcmp(g_flash + START_BYTES, lf_ia_trace_golden_bin, lf_ia_trace_golden_bin_len) == 0);
    parsed_t p;
    parse_stream(&p);
    CHECK(p.bad == 0 && p.by_type[16] == 3 && p.by_type[1] == g_recovered[1]);
    printf("ok shares the area with the interactive log, its entries kept\n");
}

static void test_other_format_erased(void) {
    blank_flash(MAX_FLASH);
    memset(g_flash, 0x5A, 3 * FLASH_LOG_PAGE);  // another format's start block and data
    CHECK(flash_log_init(count_entry));
    CHECK(m_store.state == FLASH_LOG_ERASING);
    append_n(16, 2, 100);  // waits in RAM
    g_erases = 0;
    g_writes = 0;
    for (int i = 0; i < 10 && m_store.state == FLASH_LOG_ERASING; i++) {
        flash_log_process(true);
        CHECK(m_store.state != FLASH_LOG_ERASING || m_store.saved == 0);  // no save while erasing
    }
    CHECK(g_erases == 3 && m_store.state == FLASH_LOG_READY);
    flash_log_save_all();
    parsed_t p;
    parse_stream(&p);
    CHECK(p.by_type[16] == 2 && p.bad == 0);
    printf("ok another format erased a page at a time, nothing saved meanwhile\n");
}

// A valid RAM state, then another build appends (or clears and appends) before this one runs again.
static void test_stale_ram_state(void) {
    blank_flash(MAX_FLASH);
    flash_log_init(NULL);
    run_quiet(2);
    append_n(16, 2, 100);
    flash_log_save_all();
    store_t keep;
    memcpy(&keep, &m_store, sizeof(keep));
    // The other build: recovers, appends its own entries, saves.
    power_cycle();
    flash_log_init(NULL);
    append_n(3, 5, 40);
    flash_log_save_all();
    const uint32_t other_end = m_store.saved;
    // This build again, with its old RAM state intact.
    memcpy(&m_store, &keep, sizeof(keep));
    memset(g_recovered, 0, sizeof(g_recovered));
    CHECK(flash_log_init(count_entry));
    CHECK(g_recovered[3] == 5 && m_store.saved == other_end);
    append_n(16, 1, 100);
    flash_log_save_all();
    CHECK(m_store.state == FLASH_LOG_READY);
    parsed_t p;
    parse_stream(&p);
    CHECK(p.bad == 0 && p.by_type[3] == 5 && p.by_type[16] == 3);
    // An erasing state goes back over every page at the next start-up.
    flash_log_clear();
    m_store.erase_next = 2 * FLASH_LOG_PAGE;  // part way through the erase
    CHECK(m_store.state == FLASH_LOG_ERASING);
    CHECK(!flash_log_init(NULL) && m_store.erase_next == 0);
    printf("ok a stale RAM state recovers instead of writing over another build\n");
}

static void test_cut_write(void) {
    blank_flash(MAX_FLASH);
    flash_log_init(NULL);
    run_quiet(2);
    append_n(16, 2, 100);
    flash_log_save_all();
    append_n(16, 1, 100);
    g_cut = 20;  // the power goes in the middle of this piece
    g_auto = false;
    flash_log_process(true);
    g_auto = true;
    power_cycle();
    memset(g_recovered, 0, sizeof(g_recovered));
    flash_log_init(count_entry);
    CHECK(g_recovered[16] == 2 && m_store.recover_bad == 1);
    append_n(16, 1, 100);
    flash_log_save_all();
    parsed_t p;
    parse_stream(&p);
    CHECK(p.by_type[16] == 3 && p.bad == 1);
    printf("ok a write cut short is skipped and counted\n");
}

static void test_full(void) {
    blank_flash(3 * FLASH_LOG_PAGE);
    flash_log_init(NULL);
    run_quiet(5);
    CHECK(m_store.state == FLASH_LOG_READY);
    const uint32_t room0 = flash_log_room();
    CHECK(room0 == 3 * FLASH_LOG_PAGE - START_BYTES - m_store.head);
    int appended = 0;
    for (int i = 0; i < 100; i++) {
        uint8_t p[500] = {0};
        if (flash_log_append(16, p, sizeof(p))) {
            appended++;
        }
        run_quiet(20);
    }
    CHECK(m_store.state == FLASH_LOG_FULL && flash_log_room() == 0);
    CHECK(m_store.dropped > 0 && appended < 100);
    parsed_t p;
    parse_stream(&p);
    CHECK(p.bad == 0 && p.by_type[16] == appended);  // read-out still sees what RAM holds
    printf("ok a full area: room 0, the rest waits in RAM, then drops\n");
}

static void test_clear_during_write(void) {
    blank_flash(MAX_FLASH);
    flash_log_init(NULL);
    run_quiet(2);
    append_n(16, 2, 100);
    flash_log_save_all();
    append_n(16, 1, 100);
    g_auto = false;
    flash_log_process(true);
    CHECK(g_op.on);
    flash_log_clear();
    sim_complete();
    flash_log_process(true);  // the old write's result is ignored
    CHECK(m_store.state == FLASH_LOG_ERASING && m_store.saved == 0);
    g_auto = true;
    run_quiet(200);
    flash_log_save_all();
    parsed_t p;
    parse_stream(&p);
    CHECK(p.by_type[16] == 0 && p.by_type[FLASH_LOG_E_FIRMWARE] == 1 && p.bad == 0);
    printf("ok a clear during a write\n");
}

static void test_ram_full(void) {
    blank_flash(MAX_FLASH);
    flash_log_init(NULL);
    int ok = 0;
    for (int i = 0; i < 40; i++) {
        uint8_t p[500] = {0};
        ok += flash_log_append(16, p, sizeof(p));
    }
    CHECK(ok == (int)((FLASH_LOG_RAM_BYTES - 44u) / 508u));
    CHECK(m_store.dropped == (uint32_t)(40 - ok));
    uint8_t big[1100] = {0};
    CHECK(!flash_log_append(16, big, sizeof(big)));  // longer than an entry can be
    printf("ok a full RAM buffer drops and counts\n");
}

static fm_lf_rec_t random_rec(uint8_t n_dips, uint8_t n_runs, uint8_t n_level) {
    fm_lf_rec_t r;
    uint8_t *b = (uint8_t *)&r;
    for (size_t i = 0; i < sizeof(r); i++) {
        b[i] = (uint8_t)rand();
    }
    r.n_dips = n_dips;
    r.n_runs = n_runs;
    r.n_level_dips = n_level;
    // The entry leaves out what lies past each count, so the decoded record has zeros there.
    memset(r.dips + n_dips, 0, (FM_DIPS - n_dips) * sizeof(fm_dip_t));
    memset(r.runs + n_runs, 0, (FM_RUNS - n_runs) * sizeof(uint16_t));
    memset(r.level_dips + n_level, 0, (FM_LEVEL_DIPS - n_level) * sizeof(fm_dip_t));
    return r;
}

static void test_round_entry(void) {
    static const uint8_t cases[][3] = {{0, 0, 0}, {2, 15, 3}, {FM_DIPS, FM_RUNS, FM_LEVEL_DIPS}, {1, 48, 0}};
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        const fm_lf_rec_t r = random_rec(cases[i][0], cases[i][1], cases[i][2]);
        uint8_t p[FM_ROUND_MAX];
        const uint32_t n = fm_round_encode(&r, p);
        CHECK(n == 4u + FM_REC_FIXED + 6u * cases[i][0] + 2u * cases[i][1] + 6u * cases[i][2]);
        fm_lf_rec_t back;
        CHECK(fm_round_decode(p, n, &back));
        CHECK(memcmp(&r, &back, sizeof(r)) == 0);
        CHECK(!fm_round_decode(p, n - 2u, &back));
    }
    CHECK(4u + FM_REC_FIXED + 240u + 96u + 192u + 8u == 648u);  // the largest entry, framing included
    printf("ok round entries decode to the same record, 112 to 640 bytes\n");
}

// A stream of field measurement entries for the page's self-test (rfid-test-tools chameleon/field/selftest.mjs): the
// interactive log's golden entries first, then two fields of rounds, an HF field and a status entry.
static void dump(const char *path) {
    srand(5);
    blank_flash(MAX_FLASH);
    flash_log_init(NULL);
    run_quiet(2);
    uint8_t buf[FM_ROUND_MAX];
    uint32_t n = 0;
    for (uint32_t pos = 0; pos < lf_ia_trace_golden_bin_len; pos += 4u * lf_ia_trace_golden_bin[pos + 2]) {
        const uint8_t *e = lf_ia_trace_golden_bin + pos;
        flash_log_append(e[1], e + 4, 4u * e[2] - 8u);  // the same payloads, padding included
    }
    for (uint16_t field = 1; field <= 2; field++) {
        for (uint8_t round = 0; round < 3; round++) {
            fm_lf_rec_t r = random_rec((uint8_t)(round * 2), (uint8_t)(14 + round), round);
            r.wake = 3;
            r.field = field;
            r.round = round;
            r.t_ms = 1000u * field + 1000u * round;
            for (uint8_t i = 0; i < r.n_runs; i++) {
                r.runs[i] = (uint16_t)(i % 2 ? 178 : 72);
            }
            r.timing_first_on = 1;
            n = fm_round_encode(&r, buf);
            flash_log_append(FM_E_ROUND, buf, n);
        }
        uint8_t f[4u + sizeof(fm_field_t)] = {0};
        const fm_field_t ff = {.wake = 3, .t_ms = 1000u * field, .dur_ms = 8300, .drops = (uint16_t)(20 + field)};
        memcpy(f, &field, 2);
        f[2] = field == 2 ? FM_FF_FLASH_WAIT : 0;
        memcpy(f + 4, &ff, sizeof(ff));
        flash_log_append(FM_E_LF_FIELD, f, sizeof(f));
    }
    uint8_t h[4u + sizeof(fm_hf_t)] = {0};
    const fm_hf_t hf = {.wake = 3, .t_ms = 500, .dur_ms = 2, .frames = 0};
    const uint16_t one = 1;
    memcpy(h, &one, 2);
    memcpy(h + 4, &hf, sizeof(hf));
    flash_log_append(FM_E_HF_FIELD, h, sizeof(h));
    fm_store_t st;
    memset(&st, 0, sizeof(st));
    st.magic = 0x31425046u;
    st.version = FM_VERSION;
    st.enabled = 1;
    st.env_mode = FM_MOD_HIGH;
    st.lf_rec_size = sizeof(fm_lf_rec_t);
    st.wake = 3;
    st.lf_recs = 6;
    st.lf_fields = 2;
    st.hf_fields = 9;
    st.hf_not_kept = 8;
    flash_log_append(FM_E_STATUS, &st, offsetof(fm_store_t, lf_cur));
    flash_log_save_all();
    FILE *f = fopen(path, "wb");
    CHECK(f != NULL);
    CHECK(fwrite(g_flash + START_BYTES, 1, m_store.saved, f) == m_store.saved);
    fclose(f);
    printf("wrote %u bytes to %s\n", (unsigned)m_store.saved, path);
}

int main(int argc, char **argv) {
    if (argc == 3 && strcmp(argv[1], "--dump") == 0) {
        dump(argv[2]);
        return 0;
    }
    test_fresh_and_quiet();
    test_one_op_at_a_time();
    test_save_all_and_recover();
    test_shared_with_interactive_log();
    test_other_format_erased();
    test_stale_ram_state();
    test_cut_write();
    test_full();
    test_clear_during_write();
    test_ram_full();
    test_round_entry();
    printf("all flash log tests passed\n");
    return 0;
}
