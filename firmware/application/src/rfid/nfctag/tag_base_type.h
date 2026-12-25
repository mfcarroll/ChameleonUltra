#ifndef TAG_BASE_TYPE_H
#define TAG_BASE_TYPE_H

// Field sensor type
typedef enum {
    // No sense of induction
    TAG_SENSE_NO,
    // Low -frequency 125kHz field induction
    TAG_SENSE_LF,
    // High -frequency 13.56MHz field induction
    TAG_SENSE_HF,
} tag_sense_type_t;

/**
 * The definition of all types of labels that support analog
 * Note that all the defined tag type below is the specific type statistics of
 * the application layer refine No longer distinguish between high and low
 * frequencies
 */
typedef enum {
    TAG_TYPE_UNDEFINED = 0,

    // old HL/LF common types, slots using these ones need to be migrated first
    OLD_TAG_TYPE_EM410X,
    OLD_TAG_TYPE_MIFARE_Mini,
    OLD_TAG_TYPE_MIFARE_1024,
    OLD_TAG_TYPE_MIFARE_2048,
    OLD_TAG_TYPE_MIFARE_4096,
    OLD_TAG_TYPE_NTAG_213,
    OLD_TAG_TYPE_NTAG_215,
    OLD_TAG_TYPE_NTAG_216,

    //////////// LF ////////////

    //////// ASK Tag-Talk-First   100
    // EM410x, EM-Micro
    TAG_TYPE_EM410X = 100,
    TAG_TYPE_EM410X_16,
    TAG_TYPE_EM410X_32,
    TAG_TYPE_EM410X_64,
    TAG_TYPE_EM410X_ELECTRA,
    // A commented number is reserved: it stands for one type and one saved data layout. Uncomment it together with
    // the type's codec, and never give it to another type.
    // FDX-B
    // TAG_TYPE_FDXB = 105,
    // Securakey
    // TAG_TYPE_SECURAKEY = 110,
    // Gallagher
    // TAG_TYPE_GALLAGHER = 120,
    // G-Prox II, also sold as Guardall
    // TAG_TYPE_GPROXII = 130,
    // InstaFob
    // TAG_TYPE_INSTAFOB = 140,
    // PAC/Stanley
    TAG_TYPE_PAC = 150,
    // Presco
    // TAG_TYPE_PRESCO = 160,
    // Visa2000
    // TAG_TYPE_VISA2000 = 165,
    // Viking
    TAG_TYPE_VIKING = 170,
    // Noralsy
    // TAG_TYPE_NORALSY = 175,
    // Jablotron
    TAG_TYPE_JABLOTRON = 180,
    // Nedap
    // TAG_TYPE_NEDAP = 185,
    // 190: raw Manchester, in the layout of PR #568
    // The general raw type, which stores its own air format
    // TAG_TYPE_LF_RAW = 191,

    //////// FSK Tag-Talk-First   200
    TAG_TYPE_HID_PROX = 200,
    TAG_TYPE_IOPROX,
    // Farpointe / Pyramid (FSK2a, RF/50) — read + emulation
    TAG_TYPE_FARPOINTE_PYRAMID,
    TAG_TYPE_PARADOX = 203,
    // 204: retired, an older Paradox layout
    // AWID
    // TAG_TYPE_AWID = 205,
    // 206: HID Prox long frame
    // WatchNET
    // TAG_TYPE_WATCHNET = 207,
    // ICT
    // TAG_TYPE_ICT = 208,
    // Keri NXT
    // TAG_TYPE_KERI_NXT = 209,
    // FDX-A
    // TAG_TYPE_FDXA = 210,

    //////// PSK Tag-Talk-First   300
    TAG_TYPE_INDALA = 300,
    // Indala 224-bit
    // TAG_TYPE_INDALA_224 = 301,
    // Keri
    // TAG_TYPE_KERI = 302,
    // NexWatch
    // TAG_TYPE_NEXWATCH = 303,
    TAG_TYPE_IDTECK = 310,
    // 311: retired, an older number for Indala
    // Motorola Flexpass
    // TAG_TYPE_FLEXPASS = 320,
    // Trovan
    // TAG_TYPE_TROVAN = 321,

    //////// Reader-Talk-First    400
    // T5577
    // EM4x05/4x69
    // EM4x50/4x70
    // Hitag series
    // 400: Hitag2

    //////////// HF ////////////

    // MIFARE Classic series     1000
    TAG_TYPE_MIFARE_Mini = 1000,
    TAG_TYPE_MIFARE_1024,
    TAG_TYPE_MIFARE_2048,
    TAG_TYPE_MIFARE_4096,
    // 1004 to 1007: MIFARE Plus
    // MFUL / NTAG series        1100
    TAG_TYPE_NTAG_213 = 1100,
    TAG_TYPE_NTAG_215,
    TAG_TYPE_NTAG_216,
    TAG_TYPE_MF0ICU1,
    TAG_TYPE_MF0ICU2,
    TAG_TYPE_MF0UL11,
    TAG_TYPE_MF0UL21,
    TAG_TYPE_NTAG_210,
    TAG_TYPE_NTAG_212,
    // DESFire series            1300
    // 1300 to 1308: DESFire EV1, EV2 and EV3

    // ST25TA series             2000
    // 2000: ST25TA

    // HF14A-4 series            3000
    TAG_TYPE_HF14A_4 = 3000,
    TAG_TYPE_SEOS,

    // 4000: ST25TB

} tag_specific_type_t;

#define TAG_SPECIFIC_TYPE_OLD2NEW_LF_VALUES \
    {OLD_TAG_TYPE_EM410X, TAG_TYPE_EM410X}

#define TAG_SPECIFIC_TYPE_OLD2NEW_HF_VALUES               \
    {OLD_TAG_TYPE_MIFARE_Mini, TAG_TYPE_MIFARE_Mini},     \
        {OLD_TAG_TYPE_MIFARE_1024, TAG_TYPE_MIFARE_1024}, \
        {OLD_TAG_TYPE_MIFARE_2048, TAG_TYPE_MIFARE_2048}, \
        {OLD_TAG_TYPE_MIFARE_4096, TAG_TYPE_MIFARE_4096}, \
        {OLD_TAG_TYPE_NTAG_213, TAG_TYPE_NTAG_213},       \
        {OLD_TAG_TYPE_NTAG_215, TAG_TYPE_NTAG_215}, {     \
        OLD_TAG_TYPE_NTAG_216, TAG_TYPE_NTAG_216          \
    }

// The LF types that aren't in lf_protocol_list.h
#define TAG_SPECIFIC_TYPE_LF_VALUES \
    TAG_TYPE_PAC, TAG_TYPE_HID_PROX, TAG_TYPE_IOPROX, TAG_TYPE_FARPOINTE_PYRAMID, TAG_TYPE_PARADOX, TAG_TYPE_VIKING, TAG_TYPE_JABLOTRON, TAG_TYPE_IDTECK, \
    TAG_TYPE_INDALA

// Tag types that use PSK1 modulation for emulation. These require the PWM
// base clock to be set to 1MHz (see lf_tag_em.c pwm_init) so the 16us
// subcarrier period can be expressed with a counter_top valid under the
// nRF52 PWM spec. Legacy ASK/FSK types keep the default 125kHz base.
#define IS_PSK1_TYPE(t) ((t) == TAG_TYPE_IDTECK || (t) == TAG_TYPE_INDALA)

#define TAG_SPECIFIC_TYPE_HF_VALUES                                   \
    TAG_TYPE_MIFARE_Mini, TAG_TYPE_MIFARE_1024, TAG_TYPE_MIFARE_2048, \
        TAG_TYPE_MIFARE_4096, TAG_TYPE_NTAG_213, TAG_TYPE_NTAG_215,   \
        TAG_TYPE_NTAG_216, TAG_TYPE_MF0ICU1, TAG_TYPE_MF0ICU2,        \
        TAG_TYPE_MF0UL11, TAG_TYPE_MF0UL21, TAG_TYPE_NTAG_210,        \
        TAG_TYPE_NTAG_212, TAG_TYPE_HF14A_4, TAG_TYPE_SEOS

typedef struct {
    tag_specific_type_t tag_hf;
    tag_specific_type_t tag_lf;
} tag_slot_specific_type_t;

#endif
