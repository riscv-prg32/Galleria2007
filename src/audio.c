/*
 * Adaptive audio implementation (see audio.h and docs/audio.md).
 */
#include "audio.h"
#include "platform.h"
#include "gen/audio_ids.h"
#include "gen/ids.h"

#define CH_AMBIENT 4
#define CH_EVENT 5
#define CH_STEREO_A 6   /* extra voices of the 8-voice stereo profile */
#define CH_STEREO_B 7
/* Voices 8.. exist only where the firmware has more than 8 (32 on the
 * ESP32-P4): there the echoes and the drops get voices of their own, so
 * they never cut LampMan's steps or each other. */
#define CH_ECHO_1 8
#define CH_ECHO_2 9
#define CH_DROPS 10

static uint8_t g_stereo;
/* Optional engine services, read from the host's feature bits at init
 * (docs/audio.md#engine-services). Every one has a fallback, so the same
 * cartridge sounds right on a host without them. */
static uint8_t g_buses;     /* music and effects on separate buses        */
static uint8_t g_timed;     /* scheduled notes, pans and bus volumes      */
static uint8_t g_wide;      /* 12 or more voices                          */
static uint32_t g_duck_end_ms, g_duck_restore_ms;

static uint8_t g_mus_state = 0xFF, g_mus_wanted;
static uint32_t g_mus_start_ms, g_now_ms, g_next_drip_ms;
static uint16_t g_rng = 0x6007;

/* Echo: one delayed, quieter copy of the last echoing effect, mirrored in
 * the stereo field (voice 7 in stereo, the ambient voice 4 in mono). */
static uint16_t g_echo_delay_ms;           /* 0 = dry space             */
static uint8_t g_echo_gain;                /* /256                      */
static uint8_t g_echo_pending, g_echo_ins, g_echo_note, g_echo_vol;
static int8_t g_echo_pan;
static uint16_t g_echo_len;
static uint32_t g_echo_due;

static uint16_t rnd(void) {
    g_rng = (uint16_t)(g_rng * 25173u + 13849u);
    return g_rng;
}

/* Track and tempo of each state (SILENCE has none). Explicit switch keeps
 * the code free of pointer tables (portable cartridges cannot relocate). */
static int state_track(uint8_t s, uint32_t *bar_ms) {
    uint32_t bpm = 84;
    int t = -1;
    switch (s) {
    case MUS_EXPLORATION: t = TRACK_EXPLORATION; bpm = TRACK_EXPLORATION_BPM; break;
    case MUS_DISCOVERY: t = TRACK_DISCOVERY; bpm = TRACK_DISCOVERY_BPM; break;
    case MUS_MYSTERY: t = TRACK_MYSTERY; bpm = TRACK_MYSTERY_BPM; break;
    case MUS_THREAT: t = TRACK_THREAT; bpm = TRACK_THREAT_BPM; break;
    case MUS_CHASE: t = TRACK_CHASE; bpm = TRACK_CHASE_BPM; break;
    case MUS_MEMORY: t = TRACK_MEMORY; bpm = TRACK_MEMORY_BPM; break;
    case MUS_TITLE: t = TRACK_TITLE; bpm = TRACK_TITLE_BPM; break;
    default: break;
    }
    *bar_ms = 4u * 60000u / bpm;
    return t;
}

/* Music ducking: the music bus drops to `level` and, after `hold_ms`,
 * returns to full volume in six steps. With scheduled bus volumes the
 * engine performs the ramp on its own clock; with buses only, the level
 * is restored at once by audio_update(). A ducking already under way is
 * not interrupted (its queued steps would undo a new one). */
static void duck(uint8_t level, uint32_t hold_ms) {
    if (!g_buses || (int32_t)(g_now_ms - g_duck_end_ms) < 0) return;
    prg32_audio_set_bus_volume(PRG32_AUDIO_BUS_MUSIC, level);
    if (g_timed) {
        uint32_t t = prg32_audio_clock_ms() + hold_ms;
        for (uint32_t i = 1; i <= 6; ++i)
            prg32_audio_set_bus_volume_at(t + i * 110u, PRG32_AUDIO_BUS_MUSIC,
                                          (uint8_t)(level + (255u - level) * i / 6u));
        g_duck_end_ms = g_now_ms + hold_ms + 700u;
    } else {
        g_duck_restore_ms = g_now_ms + hold_ms;
        g_duck_end_ms = g_duck_restore_ms;
    }
}

static void start_state(uint8_t s, int urgent) {
    uint32_t bar;
    int t = state_track(s, &bar);
    /* A calm change fades the new music in on the engine clock; urgent
     * changes (chase, threat, the wall's silence) still cut at once. */
    if (!urgent && t >= 0 && g_timed && g_mus_state != 0xFF) {
        g_duck_end_ms = 0;
        duck(70, 0);
    }
    g_mus_state = s;
    g_mus_start_ms = g_now_ms;
    if (t < 0) {
        prg32_audio_stop_track();
        for (uint8_t ch = 0; ch < 4; ++ch) prg32_audio_note_off(ch);
    } else {
        prg32_audio_play_track((uint16_t)t);
    }
}

void audio_init(void) {
    uint32_t f = g2007_host_features();
    g_stereo = (uint8_t)(prg32_audio_get_mode() == PRG32_AUDIO_MODE_STEREO);
    g_buses = (uint8_t)((f & PRG32_FEATURE_AUDIO_BUSES) != 0);
    g_timed = (uint8_t)(g_buses && (f & PRG32_FEATURE_AUDIO_SCHEDULE) && (f & PRG32_FEATURE_AUDIO_MIX));
    /* Per-bus channel mixes: an effect's pan never leaks into the music. */
    if (g_timed) prg32_audio_set_mix_mode(PRG32_AUDIO_MIX_PER_BUS);
    g_wide = (uint8_t)((f & PRG32_FEATURE_AUDIO_VOICES) && prg32_audio_voice_count() >= 12);
    g_duck_end_ms = 0;
    g_mus_state = 0xFF;
    g_mus_wanted = MUS_TITLE;
    g_next_drip_ms = 0;
    g_echo_pending = 0;
    audio_set_space(ZONE_ACCESS);
}

void audio_set_space(uint8_t zone) {
    /* Delay ~ path to the nearest big surface and back; gain ~ how hard
     * and how enclosed the space is. Tuned by ear, kept subtle. */
    switch (zone) {
    case ZONE_CISTERN: g_echo_delay_ms = 230; g_echo_gain = 120; break;   /* tall shaft, water */
    case ZONE_VEHICLES: g_echo_delay_ms = 170; g_echo_gain = 90; break;   /* the big hall */
    case ZONE_TUNNEL: g_echo_delay_ms = 120; g_echo_gain = 80; break;
    case ZONE_CAVITY: g_echo_delay_ms = 190; g_echo_gain = 100; break;
    case ZONE_STAIRS: g_echo_delay_ms = 90; g_echo_gain = 70; break;
    case ZONE_SHELTER: g_echo_delay_ms = 70; g_echo_gain = 50; break;    /* plaster, small rooms */
    default: g_echo_delay_ms = 0; g_echo_gain = 0; break;
    }
}

uint8_t audio_current(void) { return g_mus_state; }

uint8_t audio_is_stereo(void) { return g_stereo; }

/* Pan is a per-voice setting read by the next note; centre (0) falls back
 * to the instrument's default pan. */
static void play(uint8_t ch, uint8_t ins, uint8_t note, uint32_t vol, uint32_t ms, int8_t pan) {
    if (vol == 0) return;
    prg32_audio_set_channel_pan(ch, pan);
    prg32_audio_note(ch, ins, note, (uint8_t)(vol > 255 ? 255 : vol), ms);
}

/* One scheduled echo tap: its pan and its note, on the engine clock. */
static void tap(uint32_t at, uint8_t ch, uint8_t ins, uint8_t note, uint32_t vol, uint32_t ms, int8_t pan) {
    if (vol == 0) return;
    prg32_audio_set_channel_pan_at(at, ch, pan);
    prg32_audio_note_at(at, ch, ins, note, (uint8_t)(vol > 255 ? 255 : vol), ms);
}

/* play() plus an echo in the current space. With scheduled calls the echo
 * has two taps, the second from the far wall, timed to the millisecond on
 * every target; otherwise one tap, played by audio_update(). */
static void play_wet(uint8_t ch, uint8_t ins, uint8_t note, uint32_t vol, uint32_t ms, int8_t pan) {
    play(ch, ins, note, vol, ms, pan);
    if (!g_echo_delay_ms || vol < 24) return;
    if (vol > 255) vol = 255;
    int8_t back = (int8_t)(pan > 0 ? -pan / 2 - 16 : -pan / 2 + 16);
    if (g_timed) {
        uint8_t e1 = g_wide ? CH_ECHO_1 : (g_stereo ? CH_STEREO_B : CH_AMBIENT);
        uint8_t e2 = g_wide ? CH_ECHO_2 : e1;
        uint32_t t = prg32_audio_clock_ms() + g_echo_delay_ms;
        uint32_t v1 = vol * g_echo_gain >> 8;
        tap(t, e1, ins, note, v1, ms, back);
        if (v1 >= 30) tap(t + g_echo_delay_ms + g_echo_delay_ms / 2, e2, ins, note, v1 * g_echo_gain >> 9, ms, (int8_t)(pan / 2));
        return;
    }
    g_echo_pending = 1;
    g_echo_ins = ins;
    g_echo_note = note;
    g_echo_vol = (uint8_t)(vol * g_echo_gain >> 8);
    g_echo_len = (uint16_t)ms;
    g_echo_pan = back;
    g_echo_due = g_now_ms + g_echo_delay_ms;
}

void audio_step(uint8_t floor) {
    static uint8_t foot;
    foot ^= 1u;                                         /* left, right, left... */
    int8_t pan = foot ? -10 : 10;
    uint8_t note = (uint8_t)(SAMPLE_PLAY_NOTE - 1 + (rnd() % 3u));   /* no two alike */
    switch (floor) {
    case STEP_GRAVEL: play_wet(CH_AMBIENT, INSTR_P_GRAVEL, note, 95, 110, pan); break;
    case STEP_WATER: play_wet(CH_AMBIENT, INSTR_P_SPLASH, note, 110, 240, pan); break;
    default: play_wet(CH_AMBIENT, INSTR_P_STONE, note, 90, 80, pan); break;
    }
}

void audio_request(uint8_t state) { g_mus_wanted = state; }

void audio_update(uint32_t now_ms, uint8_t ambient_water) {
    g_now_ms = now_ms;
    if (g_mus_wanted != g_mus_state) {
        int urgent = g_mus_state == 0xFF || g_mus_wanted == MUS_CHASE ||
                     g_mus_wanted == MUS_THREAT || g_mus_wanted == MUS_DISCOVERY ||
                     g_mus_wanted == MUS_SILENCE || g_mus_state == MUS_SILENCE;
        uint32_t bar;
        state_track(g_mus_state, &bar);
        uint32_t into_bar = (now_ms - g_mus_start_ms) % bar;
        /* Never cut the discovery motif short. */
        if (g_mus_state == MUS_DISCOVERY && now_ms - g_mus_start_ms < 2600) urgent = 0, into_bar = 1000;
        if (urgent || into_bar < 60) start_state(g_mus_wanted, urgent);
    }
    if (g_duck_restore_ms && (int32_t)(now_ms - g_duck_restore_ms) >= 0) {
        g_duck_restore_ms = 0;
        prg32_audio_set_bus_volume(PRG32_AUDIO_BUS_MUSIC, 255);
    }
    if (g_echo_pending && (int32_t)(now_ms - g_echo_due) >= 0) {
        g_echo_pending = 0;
        play(g_stereo ? CH_STEREO_B : CH_AMBIENT, g_echo_ins, g_echo_note, g_echo_vol, g_echo_len, g_echo_pan);
    }
    /* Environment: water drops, more frequent near the cistern. */
    if ((int32_t)(now_ms - g_next_drip_ms) >= 0) {
        if (g_next_drip_ms) {
            /* Drops fall somewhere around the listener: random side. */
            int8_t pan = (int8_t)((int)(rnd() % 113u) - 56);
            play(g_wide ? CH_DROPS : (g_stereo ? CH_STEREO_B : CH_AMBIENT), INSTR_P_DRIP,
                 (uint8_t)(SAMPLE_PLAY_NOTE - 2 + (rnd() % 5u)), ambient_water ? 110 : 60, 130, pan);
        }
        g_next_drip_ms = now_ms + (ambient_water ? 900u : 2500u) + (rnd() % 4000u);
    }
}

void audio_sfx_at(uint8_t sfx, int8_t pan, uint8_t gain) {
    uint32_t g = gain;
    uint8_t amb = CH_AMBIENT, ev = CH_EVENT;
    uint8_t far = g_stereo ? CH_STEREO_A : CH_AMBIENT;   /* LampMan, distant events */
    switch (sfx) {
    case SFX_STEP: audio_step(STEP_STONE); break;
    case SFX_CLICK: play(ev, INSTR_CLICK, 86, 110 * g / 255, 25, 14); break;   /* torch hand */
    case SFX_PICK: play(ev, INSTR_CHIME, 79, 140 * g / 255, 140, pan); duck(170, 150); break;
    case SFX_DROP: play_wet(ev, INSTR_P_GRAVEL, SAMPLE_PLAY_NOTE - 5, 150 * g / 255, 110, pan); break;
    case SFX_MENU: play(ev, INSTR_CLICK, 72, 90 * g / 255, 30, 0); break;
    case SFX_REGISTER: play(ev, INSTR_CHIME, 88, 150 * g / 255, 200, pan); duck(140, 250); break;
    case SFX_DOOR:
        play_wet(ev, INSTR_P_CLANK, SAMPLE_PLAY_NOTE - 3, 200 * g / 255, 220, pan);
        if (g_stereo) play(CH_STEREO_A, INSTR_RUMBLE, 40, 150 * g / 255, 500, pan);
        break;
    case SFX_CLANK: play_wet(ev, INSTR_P_CLANK, SAMPLE_PLAY_NOTE, 180 * g / 255, 220, pan); break;
    case SFX_HEART: play(ev, INSTR_P_HEART, SAMPLE_PLAY_NOTE, 200 * g / 255, 300, 0); break;
    case SFX_SPLASH: play_wet(amb, INSTR_P_SPLASH, SAMPLE_PLAY_NOTE - 4, 200 * g / 255, 240, pan); break;
    case SFX_RUMBLE:
        duck((uint8_t)(255 - g / 2), 1200);
        play(ev, INSTR_RUMBLE, 28, 230 * g / 255, 1600, pan);
        if (g_stereo) play(CH_STEREO_B, INSTR_RUMBLE, 33, 170 * g / 255, 1300, (int8_t)-pan);
        break;
    case SFX_DRIP: play_wet(amb, INSTR_P_DRIP, SAMPLE_PLAY_NOTE, 120 * g / 255, 130, pan); break;
    case SFX_ALERT: duck(120, 500); play_wet(far, INSTR_ALERT, 62, 160 * g / 255, 320, pan); break;
    case SFX_CAUGHT: duck(40, 2200); play(ev, INSTR_ALERT, 49, 200 * g / 255, 900, 0); break;
    case SFX_WATER: play_wet(amb, INSTR_P_SPLASH, SAMPLE_PLAY_NOTE + 2, 140 * g / 255, 240, pan); break;
    case SFX_LAMP_STEP: play(far, INSTR_HEAVY, (uint8_t)(31 + (rnd() & 1)), 120 * g / 255, 70, pan); break;
    default: break;
    }
}

void audio_sfx(uint8_t sfx) { audio_sfx_at(sfx, 0, 255); }
