/*
 * Input abstraction. The game is fully playable with the minimal PRG32
 * controller (D-pad, A, B):
 *
 *   UP/DOWN move, LEFT/RIGHT rotate, A interact, B torch, A+B backpack.
 *
 * Controllers with more inputs (PRG32 ABI 1.8: C, D, L, R and an analog
 * stick) add shortcuts: L/R strafe, C torch, D backpack, and the stick turns
 * and walks proportionally (prg32_input_axis_x/y give +-127 for the digital
 * directions, so the same code serves both).
 *
 * A and B fire on the *chord-resolved* edge: when one of them goes down we
 * wait up to G2007_CHORD_MS for the other. If both are held inside the
 * window the A+B chord fires once and the single actions are suppressed
 * until both buttons are released; otherwise the single action fires when
 * the window expires or the button is released, whichever comes first.
 * START (where present) is an extra shortcut for the backpack.
 */
#ifndef G2007_INPUT_H
#define G2007_INPUT_H

#include <stdint.h>

enum {
    IN_UP = 1u << 0, IN_DOWN = 1u << 1, IN_LEFT = 1u << 2, IN_RIGHT = 1u << 3,
    IN_A = 1u << 4, IN_B = 1u << 5, IN_START = 1u << 6,
    IN_C = 1u << 7, IN_D = 1u << 8, IN_L = 1u << 9, IN_R = 1u << 10
};

typedef struct {
    uint16_t held;       /* IN_* currently down (raw)                  */
    uint16_t pressed;    /* rising edges of everything but A and B     */
    int8_t ax, ay;       /* stick or D-pad axes, -127..127 (x right, y down) */
    uint8_t act_a;       /* resolved single A action this frame        */
    uint8_t act_b;       /* resolved single B action this frame        */
    uint8_t act_ab;      /* resolved A+B chord this frame              */
    uint8_t a_hold;      /* A held long enough to be a "hold" (not chord) */
    /* chord state machine */
    uint8_t pending;     /* IN_A / IN_B waiting for the chord window   */
    uint8_t chorded;     /* chord fired; wait for full release         */
    uint32_t pending_ms;
} InputState;

void input_reset(InputState *in);
/* Pure core, unit-testable: feed raw IN_* bits and the time in ms. */
void input_feed(InputState *in, uint16_t raw, uint32_t now_ms);
/* Axes for movement: (0, 0) when no stick is present and no direction is
 * held. Defaults to the D-pad when the host provides no axis call. */
void input_feed_axes(InputState *in, int32_t ax, int32_t ay);
/* Read PRG32 buttons and feed them. */
void input_update(InputState *in);

#endif
