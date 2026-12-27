#include "lf_emu_trim.h"

#include <math.h>
#include <string.h>

#include "lf_carrier_look.h"
#include "lf_emu_options.h"
#ifdef LF_EMU_LOG
#include "lf_emu_log.h"
#endif
#include "protocols/protocols.h"

// A look's error is about 2000 ppm over its ripple, rms, and at best 1 ppm. A PSK card that plays 5 ppm off fades after
// about half a second, so one look is good enough in a strong field only. In a weak one, looks have to be averaged.
// Every estimate therefore has a weight, 1 / (its rms error in ppm)^2. Averaging adds the weights.
#define LOOK_ERROR_COUNTS (2000.0f)
// An average gets no heavier than one perfect look, so that it follows a carrier that drifts
#define MAX_WEIGHT (1.0f)
// Good enough to stop measuring and to store: 2 ppm rms
#define GOOD_WEIGHT (0.25f)
// Two estimates are the same reader's if they differ by at most this many times their combined rms error
#define SAME_READER_ERRORS (3.0f)
// An estimate from fewer looks than this can be wrong altogether: a field that comes or goes during a look can give a
// wrong answer
#define CONFIRMED_LOOKS (2u)
// The first look of a field can be off by this much. A first look this close to a reader known from later looks doesn't
// replace it.
#define FIRST_LOOK_PPM (45.0f)
// If this many first looks in a row were held back, the next one counts. A reader with short fields never gets a later look.
#define FIRST_LOOKS_HELD (2u)
// Looks at less ripple than this only count in their own field
#define STRONG_RIPPLE (400u)
// The stored value changes if the reader is further from it than this
#define STORE_PPM (5.0f)
// A smaller change of the trim isn't worth a render, which takes about 3 ms and would delay the field's first frame
#define RENDER_PPM (1.0f)
// The bursts of about 0.5 s that a look follows, until the estimate is good: each of the first 8, then every tenth
#define LOOK_EVERY_BURST (8u)
#define LOOK_LATER_BURSTS (10u)

// The phase of a PSK burst, in 16 MHz ticks after a crest of the carrier on LF_RSSI. A carrier cycle is 128 ticks.
// A reader sees a subcarrier of half the carrier through one sample or crest per carrier cycle. If the card switches its
// load at the wrong phase, that signal cancels, and a trimmed card would stay there for the whole burst.
// On one Ultra at a Proxmark3, that phase is at 56 and the signal is best at 80. At PHASE_OFFSET, the
// largest drift leaves the most signal (test_lf_trim_carrier.py --phase).
// Every other burst plays 2 * PHASE_STEP later, so that a reader whose weak phase is elsewhere misses one burst at most.
#define PHASE_OFFSET (113u)
#define PHASE_STEP (16u)

// The same for a card that drives the antenna. What the reader hears depends on the phase of the driven signal against the
// reader's carrier, and repeats every half carrier cycle. On one Ultra at a Proxmark3 the signal is within 2 % of its best
// from 56 to 72, and at 32 and 96 it is weakest.
#define DRIVE_OFFSET (64u)

// LF_EMU_LATE_START, from the time the field interrupt runs. That is about 0.1 ms after the field comes on, and a T5577
// starts 2.2 ms after it.
#define LATE_START_US (2100u)
// What the measurements take of that time. A long look takes more than all of it.
#define CHECK_US (1600u)
#define CREST_US (1000u)

// LF_EMU_MODE_AUTO. Some readers only read the drive, and others only stock. The strength of the field doesn't tell which,
// so the card plays both in turns, by the clock. A turn's length is in frames and grows from round to round within a field.
// Stock: the first turn is longer than a pulse of 130 ms, so that such a pulse isn't cut. A Flipper Zero didn't read a
// card reliably that changed over sooner than after 12 frames.
// The numbers are even, because the player stops after two frames.
static const uint8_t STOCK_FRAMES[] = {4, 8, 16};
// The drive plays on through a gap in the reader's field, so one turn can cover several of the reader's pulses. A reader in
// a printer only read a card that did.
static const uint8_t DRIVE_FRAMES[] = {16, 16, 32, 64};
// 1: the lengths grow on from field to field until lf_emu_trim_on_quiet(). A reader that pulses then gets the long turns too.
// BENCH ONLY: bit 7 of the slot's flags switches it at run time
#ifndef LF_EMU_AUTO_CARRY
#define LF_EMU_AUTO_CARRY (lf_emu_options_get(m_trim.slot).flags & 0x80)
#endif
#define DRIVE_TURN_MAX_MS (1900u)  // less than the player's LF_DRIVE_CHECK_MS
// The player's timer runs on from turn to turn, so it can count up to one tick of 50 ms more than a turn has played. With
// this slack, a turn has all of its frames, and sometimes two more.
#define TURN_SLACK_MS (55u)

typedef struct {
    float ppm;
    float weight;  // 0: no estimate
    uint8_t n;     // looks in it. The stored value counts as CONFIRMED_LOOKS
} estimate_t;

static struct {
    uint8_t slot;
    bool active;
    bool psk;
    bool drive;        // LF_EMU_MODE_DRIVE
    bool turns;        // LF_EMU_MODE_AUTO. `drive` is false then
    bool heard;        // a measurement in this field gave the reader
    bool late_phase;   // of the last burst. It alternates across fields too
    bool settled;      // no more looks in this field
    bool late_start;   // LF_EMU_LATE_START
    uint16_t measured_us;  // at the field's start
    uint16_t bursts;   // in this field
    estimate_t known;  // from strong looks, in this field and before, or the stored value
    bool known_later;  // `known` has a look in it that wasn't the first of its field, or is the stored value
    uint8_t held;      // first looks in a row that didn't replace `known`
    estimate_t weak;   // from this field's weak looks
    struct {
        uint32_t frame_us;
        bool driving;       // the current turn, or the last one
        bool next_drives;
        bool over;
        uint8_t round;      // drive turns in this field, or since the last quiet time with LF_EMU_AUTO_CARRY
        uint16_t played_ms;
        bool seen;          // the watch saw the field in this turn
        bool began_driving; // the field's first turn
        bool passed;        // a turn has ended in this field
    } turn;
    lf_emu_trim_status_t status;
} m_trim;

// TEST BUILD ONLY: lf_emu_log.h
static void log_field(void) {
#ifdef LF_EMU_LOG
    const lf_emu_slot_options_t options = lf_emu_options_get(m_trim.slot);
    lf_emu_log_field(m_trim.slot, options.mode, options.flags, options.learned_ppm);
#endif
}

static void log_play(void) {
#ifdef LF_EMU_LOG
    lf_emu_log_play(lf_emu_trim_drives(), m_trim.status.trim_ppm10);
#endif
}

static void log_look(bool ok, const lf_carrier_result_t *r) {
    (void)ok;
    (void)r;
#ifdef LF_EMU_LOG
    lf_emu_log_look(ok, r->ppm10, r->ripple);
#endif
}

static bool confirmed(const estimate_t *e) {
    return e->n >= CONFIRMED_LOOKS && e->weight >= GOOD_WEIGHT;
}

static bool same_reader(const estimate_t *a, const estimate_t *b) {
    if (a->weight == 0.0f || b->weight == 0.0f) {
        return false;
    }
    return fabsf(a->ppm - b->ppm) <= SAME_READER_ERRORS * sqrtf(1.0f / a->weight + 1.0f / b->weight);
}

static void average_in(estimate_t *to, const estimate_t *from) {
    const float sum = to->weight + from->weight;
    if (sum == 0.0f) {
        return;
    }
    to->ppm = (to->ppm * to->weight + from->ppm * from->weight) / sum;
    to->weight = sum > MAX_WEIGHT ? MAX_WEIGHT : sum;
    to->n = to->n > UINT8_MAX - from->n ? UINT8_MAX : to->n + from->n;
}

static estimate_t stored_estimate(void) {
    const lf_emu_slot_options_t options = lf_emu_options_get(m_trim.slot);
    if (!(options.flags & LF_EMU_LEARNED_VALID)) {
        return (estimate_t) {0};
    }
    return (estimate_t) {.ppm = options.learned_ppm, .weight = GOOD_WEIGHT, .n = CONFIRMED_LOOKS};
}

static void set_trim(const estimate_t *e) {
    const float ppm = e->weight > 0.0f ? e->ppm : 0.0f;
    if (fabsf(ppm - (float)m_trim.status.trim_ppm10 / 10.0f) >= RENDER_PPM) {
        m_trim.status.trim_ppm10 = (int32_t)lroundf(ppm * 10.0f);
    }
}

// Takes a long look. A refused one leaves the trim as it is. first: before the field's first frame.
static void look(bool first) {
    lf_carrier_result_t r = {0};
    m_trim.status.looks++;
    if (!lf_carrier_look(&r)) {
        m_trim.status.refused++;
        log_look(false, &r);
        return;
    }
    m_trim.measured_us = LATE_START_US;
    log_look(r.status == LF_CARRIER_OK, &r);
    if (r.status != LF_CARRIER_OK) {
        m_trim.status.refused++;
        return;
    }
    m_trim.heard = true;
    const float accuracy = (float)r.ripple / LOOK_ERROR_COUNTS;
    const estimate_t now = {
        .ppm = (float)r.ppm10 / 10.0f,
        .weight = accuracy < 1.0f ? accuracy * accuracy : MAX_WEIGHT,
        .n = 1,
    };
    if (first && m_trim.known_later && !same_reader(&m_trim.known, &now) &&
            fabsf(now.ppm - m_trim.known.ppm) <= FIRST_LOOK_PPM && m_trim.held < FIRST_LOOKS_HELD) {
        // Probably the known reader. The field's next look decides.
        m_trim.held++;
        set_trim(&m_trim.known);
        return;
    }
    m_trim.held = 0;
    if (r.ripple >= STRONG_RIPPLE) {
        if (!same_reader(&m_trim.known, &now)) {
            // Another reader, or a wrong look, now or before. The stored value decides between the last two.
            const estimate_t stored = stored_estimate();
            m_trim.known = same_reader(&stored, &now) ? stored : (estimate_t) {0};
            m_trim.known_later = m_trim.known.weight > 0.0f;
        }
        average_in(&m_trim.known, &now);
        m_trim.known_later |= !first;
        set_trim(&m_trim.known);
        m_trim.settled = confirmed(&m_trim.known);
    } else {
        if (!same_reader(&m_trim.weak, &now)) {
            m_trim.weak = (estimate_t) {0};
        }
        average_in(&m_trim.weak, &now);
        estimate_t best = m_trim.weak;
        if (same_reader(&m_trim.known, &m_trim.weak)) {
            average_in(&best, &m_trim.known);
        }
        set_trim(&best);
        // Without the known reader's weight: weak looks can't tell another reader close by from the known one
        m_trim.settled = confirmed(&m_trim.weak);
    }
}

bool lf_emu_mode_supported(uint8_t mode) {
#if defined(PROJECT_CHAMELEON_LITE)
    return mode <= LF_EMU_MODE_AUTO && mode != LF_EMU_MODE_DRIVE;
#else
    return mode <= LF_EMU_MODE_AUTO;
#endif
}

bool lf_emu_trim_on_load(uint8_t slot, uint8_t emu_flags, const lf_modulation_t *mod, lf_emu_plan_t *plan) {
    memset(&m_trim, 0, sizeof(m_trim));
    m_trim.slot = slot;
    m_trim.status.mode = LF_EMU_MODE_STOCK;
    const lf_emu_slot_options_t options = lf_emu_options_get(slot);
    const uint8_t mode = options.mode;
    const bool type_is_late = (emu_flags & LF_EMU_LATE) && mode != LF_EMU_MODE_STOCK;
    m_trim.late_start = (options.flags & LF_EMU_LATE_START) || (type_is_late && !(options.flags & LF_EMU_EARLY_START));
    if (mode != LF_EMU_MODE_DEFAULT) {
        emu_flags = mode == LF_EMU_MODE_TRIM    ? LF_EMU_TRIM
                    : mode == LF_EMU_MODE_DRIVE ? LF_EMU_DRIVE
                    : mode == LF_EMU_MODE_AUTO  ? LF_EMU_AUTO
                                                : 0;
    }
    const bool can_drive = lf_emu_mode_supported(LF_EMU_MODE_DRIVE);
    const bool drive = (emu_flags & LF_EMU_DRIVE) && can_drive;
    const bool turns = (emu_flags & LF_EMU_AUTO) && can_drive && mod != NULL && mod->modulation == LF_MODULATION_FSK;
    // A PSK card can't use the drive. Without the trim, its signal fades in and out with most readers.
    const bool auto_trims = (emu_flags & LF_EMU_AUTO) && mod != NULL && mod->modulation == LF_MODULATION_PSK;
    const bool wanted = drive || turns || auto_trims || (emu_flags & LF_EMU_TRIM);
    // At 134.2 kHz the carrier's harmonics fold onto its own line for common readers, and a look there can be over
    // 100 ppm off. lf_carrier.h has the ranges.
    // If these cards get the trim, render them after a refused look too: LF_TICKS_PER_CYCLE_134 is about 1890 ppm fast,
    // and a trim of 0 corrects that.
    if (!wanted || mod == NULL || (mod->flags & LF_MODF_CARRIER_134)) {
        return false;
    }
    m_trim.active = true;
    // ASK and PSK hold a level for longer than a subcarrier period, and the driver would then feed a constant current
    m_trim.drive = drive && mod->modulation == LF_MODULATION_FSK;
    m_trim.status.mode = m_trim.drive ? LF_EMU_MODE_DRIVE : LF_EMU_MODE_TRIM;
    m_trim.psk = mod->modulation == LF_MODULATION_PSK;
    m_trim.known = stored_estimate();
    m_trim.known_later = m_trim.known.weight > 0.0f;
    if (turns) {
        m_trim.turns = true;
        m_trim.drive = false;
        m_trim.status.mode = LF_EMU_MODE_AUTO;
        const uint32_t bits = mod->frame_bits * ((mod->flags & LF_MODF_TWICE) ? 2u : 1u) +
                              ((mod->flags & LF_MODF_TERMINATOR) ? LF_TERMINATOR_BITS : 0u);
        m_trim.turn.frame_us = bits * mod->bit_cycles * 8u;
    } else {
        set_trim(&m_trim.known);
    }
    plan->trim_ppm10 = m_trim.status.trim_ppm10;
    return true;
}

bool lf_emu_trim_active(void) {
    return m_trim.active;
}

bool lf_emu_trim_phased(void) {
    // The level of an ASK or FSK card hardly depends on the phase
    return m_trim.active && m_trim.psk;
}

bool lf_emu_trim_drives(void) {
    // A driven card at the wrong frequency fades in and out, so a card that hasn't heard its reader modulates the load
    return m_trim.turns ? m_trim.turn.driving : m_trim.drive && m_trim.heard;
}

bool lf_emu_trim_takes_turns(void) {
    return m_trim.turns;
}

// Starts the turn that is due. first: at a field's start
static void start_turn(bool first) {
    m_trim.turn.driving = false;
    if (m_trim.turn.next_drives) {
        // Without an answer, the reader that the slot knows is the best guess, or a weak look earlier in the field. If there is
        // neither, this is another stock turn.
        const estimate_t *guess = m_trim.known.weight > 0.0f ? &m_trim.known : &m_trim.weak;
        set_trim(guess);
        m_trim.turn.driving = guess->weight > 0.0f;
        m_trim.heard = false;
        look(first);
        m_trim.turn.driving |= m_trim.heard;
    }
    if (m_trim.turn.driving) {
        m_trim.status.had_drive = true;
    } else {
        // No trim until the looks of this field agree on the reader. Another reader's could be further off than none.
        if (!m_trim.settled) {
            m_trim.status.trim_ppm10 = 0;
        }
        m_trim.status.had_stock = true;
    }
    m_trim.turn.over = false;
    m_trim.turn.seen = false;
    m_trim.turn.played_ms = 0;
}

static void end_turn(void) {
    if (m_trim.turn.driving && m_trim.turn.round < UINT8_MAX) {
        m_trim.turn.round++;
    }
    m_trim.turn.next_drives = !m_trim.turn.driving;
    m_trim.turn.passed = true;
}

bool lf_emu_trim_turn_over(uint16_t ms, bool seen) {
    if (!m_trim.turns) {
        return false;
    }
    m_trim.turn.played_ms = m_trim.turn.played_ms > UINT16_MAX - ms ? UINT16_MAX : m_trim.turn.played_ms + ms;
    m_trim.turn.seen |= seen;
    const uint8_t round = m_trim.turn.round;
    uint32_t frames;
    if (m_trim.turn.driving) {
        frames = DRIVE_FRAMES[round < sizeof(DRIVE_FRAMES) ? round : sizeof(DRIVE_FRAMES) - 1];
    } else {
        frames = STOCK_FRAMES[round < sizeof(STOCK_FRAMES) ? round : sizeof(STOCK_FRAMES) - 1];
    }
    uint32_t end_us = frames * m_trim.turn.frame_us;
    if (m_trim.turn.driving && end_us > DRIVE_TURN_MAX_MS * 1000u) {
        end_us = DRIVE_TURN_MAX_MS * 1000u;
    }
    // In the last two frames, because the player finishes the two that it plays
    m_trim.turn.over = m_trim.turn.played_ms * 1000u + 2u * m_trim.turn.frame_us >= end_us + TURN_SLACK_MS * 1000u;
    return m_trim.turn.over;
}

void lf_emu_trim_on_quiet(void) {
    m_trim.turn.round = 0;
    m_trim.turn.next_drives = false;
}

static bool on_field(lf_emu_plan_t *plan) {
    if (!m_trim.active) {
        return false;
    }
    const int32_t rendered = m_trim.status.trim_ppm10;
    m_trim.status.fields++;
    m_trim.bursts = 0;
    m_trim.heard = false;
    m_trim.settled = false;
    m_trim.measured_us = 0;
    m_trim.weak = (estimate_t) {0};
    if (m_trim.turns) {
        m_trim.status.had_stock = m_trim.status.had_drive = false;
        if (!LF_EMU_AUTO_CARRY) {
            m_trim.turn.round = 0;
        }
        start_turn(true);
        m_trim.turn.began_driving = m_trim.turn.driving;
        m_trim.turn.passed = false;
        plan->trim_ppm10 = m_trim.status.trim_ppm10;
        return plan->trim_ppm10 != rendered;
    }
    set_trim(&m_trim.known);

    bool differs = false;
    // The short check lets a reader up to 75 ppm away pass. PSK reads already fail at half of that, and a driven card fades
    // at any error.
    if (m_trim.psk || m_trim.drive || !confirmed(&m_trim.known)) {
        look(true);
    } else {
        m_trim.status.checks++;
        // If the check can't run, a look can't either, and the known reader is the best guess
        const bool ran = lf_carrier_check(m_trim.status.trim_ppm10, &differs);
        m_trim.measured_us = ran ? CHECK_US : 0;
        if (ran && differs) {
            m_trim.status.differed++;
            look(true);
        }
    }
    plan->trim_ppm10 = m_trim.status.trim_ppm10;
    return plan->trim_ppm10 != rendered;
}

bool lf_emu_trim_on_field(lf_emu_plan_t *plan) {
    log_field();
    const bool render = on_field(plan);
    log_play();
    return render;
}

uint16_t lf_emu_trim_start_wait_us(void) {
    const uint16_t taken = m_trim.measured_us + (lf_emu_trim_drives() || lf_emu_trim_phased() ? CREST_US : 0);
    return m_trim.late_start && taken < LATE_START_US ? LATE_START_US - taken : 0;
}

bool lf_emu_trim_on_burst(uint8_t *offset) {
    const bool drives = lf_emu_trim_drives();
    if ((!drives && !lf_emu_trim_phased()) || !lf_carrier_find_crest(m_trim.status.trim_ppm10)) {
        return false;
    }
    if (drives) {
        *offset = DRIVE_OFFSET;
        return true;
    }
    m_trim.late_phase = !m_trim.late_phase;
    *offset = m_trim.late_phase ? PHASE_OFFSET + PHASE_STEP : PHASE_OFFSET - PHASE_STEP;
    return true;
}

// Whether a look follows this burst of the field
static bool look_due(uint16_t burst) {
    return m_trim.active && !m_trim.settled && (burst <= LOOK_EVERY_BURST || burst % LOOK_LATER_BURSTS == 0);
}

bool lf_emu_trim_burst_passed(void) {
    if (m_trim.turns) {
        return false;  // lf_emu_trim_turn_over() decides
    }
    if (look_due(m_trim.bursts + 1)) {
        return true;  // lf_emu_trim_on_burst_end() counts this burst
    }
    m_trim.bursts++;
    return false;
}

static bool on_burst_end(lf_emu_plan_t *plan) {
    if (m_trim.turns) {
        // The player also stops within a turn, to check the field
        if (!m_trim.turn.over) {
            return false;
        }
        const int32_t rendered = m_trim.status.trim_ppm10;
        end_turn();
        start_turn(false);
        plan->trim_ppm10 = m_trim.status.trim_ppm10;
        return plan->trim_ppm10 != rendered;
    }
    m_trim.bursts++;
    // A driven card can't see that one reader left and another one came, so every pause measures
    const bool drives = lf_emu_trim_drives();
    if (!drives && !look_due(m_trim.bursts)) {
        return false;
    }
    const int32_t rendered = m_trim.status.trim_ppm10;
    const bool settled = m_trim.settled;
    look(false);
    if (drives && settled && !m_trim.settled) {
        m_trim.bursts = 0;  // another reader: the looks follow as in a new field
    }
    plan->trim_ppm10 = m_trim.status.trim_ppm10;
    return plan->trim_ppm10 != rendered;
}

bool lf_emu_trim_on_burst_end(lf_emu_plan_t *plan) {
    const bool render = on_burst_end(plan);
    log_play();
    return render;
}

void lf_emu_trim_on_field_lost(void) {
#ifdef LF_EMU_LOG
    lf_emu_log_field_lost();
#endif
    // A reader's short idle poll doesn't use up a stock turn
    if (m_trim.turns && (m_trim.turn.driving || m_trim.turn.seen || m_trim.turn.passed)) {
        end_turn();
        // Not from the turn that the field ended on. That turn may have had only the rest of a pulse, and at some pulse
        // rates every turn of one kind would.
        m_trim.turn.next_drives = !m_trim.turn.began_driving;
    }
    if (!m_trim.active || !confirmed(&m_trim.known)) {
        return;
    }
    lf_emu_slot_options_t options = lf_emu_options_get(m_trim.slot);
    if ((options.flags & LF_EMU_LEARNED_VALID) && fabsf(m_trim.known.ppm - options.learned_ppm) <= STORE_PPM) {
        return;
    }
    options.flags |= LF_EMU_LEARNED_VALID;
    options.learned_ppm = (int16_t)lroundf(m_trim.known.ppm);
    lf_emu_options_set(m_trim.slot, options);
}

bool lf_emu_trim_load_in_step(void) {
    return lf_emu_options_get(m_trim.slot).flags & 0x40;
}

void lf_emu_trim_status(lf_emu_trim_status_t *s) {
    *s = m_trim.status;
    s->drives = lf_emu_trim_drives();
}
