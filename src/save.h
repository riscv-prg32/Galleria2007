/*
 * Autosave and CONTINUE on the PRG32 save store (ABI 1.9, feature
 * PRG32_FEATURE_SAVES). See docs/gameplay.md#autosave.
 *
 * Slot 0 (the store's autosave slot) holds one SaveData. The game writes it
 * at most once a second, and only when the progress itself changed: world
 * flags, items, the backpack, the checkpoint, the Archive, the automap.
 * Hosts without the feature (or with a full or failing store) simply play
 * without saving: the game never depends on it.
 */
#ifndef G2007_SAVE_H
#define G2007_SAVE_H

#include <stdint.h>
#include "game.h"

/* Layout version of SaveData. Saves of another schema are ignored. */
#define G2007_SAVE_SCHEMA 1u
#define G2007_SAVE_SLOT 0u

/* Boot: read the save, restore the Archive knowledge it carries. */
void save_boot(Game *g);
/* A save of an unfinished game exists: the title offers CONTINUE. */
int save_can_continue(void);
/* Rebuild the session from the save (after new_session). 1 on success. */
int save_resume(Game *g);
/* Once a second: write the progress if it changed (and is safe to write). */
void save_tick(Game *g);

#endif
