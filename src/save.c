/*
 * Autosave and CONTINUE (see save.h and docs/gameplay.md#autosave).
 *
 * The payload is a flat structure without pointers, written as bytes, with
 * the same layout in every language edition. The store keeps saves per
 * application, so each edition keeps its own.
 */
#include "save.h"
#include "platform.h"

#define SAVE_MAGIC 0x37303032u     /* "2007" */

typedef struct {
    uint32_t magic;
    uint32_t play_ticks;           /* not part of the change check       */
    uint32_t visited, registered, render_seen;
    WorldState world;
    Backpack pack;
    uint16_t tag;
    uint8_t checkpoint, archive, zones_seen, finds, secrets, shared;
    uint8_t lamp_started, lamp_warned, light, finished;
} SaveData;

typedef char check_save_fits[(sizeof(SaveData) <= 512) ? 1 : -1];

static SaveData g_save;            /* staging buffer (no stack copy)     */
static uint8_t g_save_on, g_save_continue;
static uint32_t g_save_hash;       /* progress last committed            */
static uint8_t g_save_wait;        /* ticks to the next check            */

static uint32_t save_hash(void) {
    uint32_t ticks = g_save.play_ticks, h = 2166136261u;
    g_save.play_ticks = 0;
    const uint8_t *b = (const uint8_t *)&g_save;
    for (unsigned i = 0; i < sizeof(g_save); ++i) h = (h ^ b[i]) * 16777619u;
    g_save.play_ticks = ticks;
    return h;
}

static void save_capture(const Game *g) {
    uint8_t *raw = (uint8_t *)&g_save;              /* padding included */
    for (unsigned i = 0; i < sizeof(g_save); ++i) raw[i] = 0;
    g_save.magic = SAVE_MAGIC;
    g_save.play_ticks = g->play_ticks;
    g_save.visited = g->visited;
    g_save.registered = g->registered;
    g_save.render_seen = g_render_seen;
    g_save.world = g_world;
    g_save.world.dirty = 0;
    g_save.pack = g->player.pack;
    g_save.tag = g->player.tag;
    g_save.checkpoint = g->player.checkpoint;
    g_save.archive = g->archive;
    g_save.zones_seen = g->zones_seen;
    g_save.finds = g->finds;
    g_save.secrets = g->secrets;
    g_save.shared = g->shared;
    g_save.lamp_started = g->lamp_started;
    g_save.lamp_warned = g->lamp_warned;
    g_save.light = g->player.light;
    g_save.finished = (uint8_t)(g->state >= GS_END);
}

void save_boot(Game *g) {
    g_save_on = 0;
    g_save_continue = 0;
    g_save_hash = 0;
#if !G2007_TEST_SCENE
    if (!(g2007_host_features() & PRG32_FEATURE_SAVES)) return;
    g_save_on = 1;
    prg32_save_info_t info;
    if (prg32_save_info(G2007_SAVE_SLOT, &info) != 0 || info.schema != G2007_SAVE_SCHEMA ||
        info.size != sizeof(g_save))
        return;
    if (prg32_save_read(G2007_SAVE_SLOT, &g_save, sizeof(g_save)) != (int)sizeof(g_save) ||
        g_save.magic != SAVE_MAGIC || g_save.world.item_count > MAX_WORLD_DROPS ||
        g_save.checkpoint >= MAP_ENTITY_COUNT)
        return;
    g->archive |= g_save.archive;               /* the Archive is knowledge */
    g_save_hash = save_hash();
    g_save_continue = (uint8_t)!g_save.finished;
#else
    (void)g;
#endif
}

int save_can_continue(void) { return g_save_continue; }

int save_resume(Game *g) {
    if (!g_save_continue) return 0;
    g_world = g_save.world;
    g_world.dirty = (1u << g_world.item_count) - 1u;   /* tell the peers   */
    g->player.pack = g_save.pack;
    g->player.tag = g_save.tag;
    g->player.checkpoint = g_save.checkpoint;
    g->player.light = g_save.light;
    g->play_ticks = g_save.play_ticks;
    g->visited = g_save.visited;
    g->registered = g_save.registered;
    g_render_seen = g_save.render_seen;
    g->archive |= g_save.archive;
    g->zones_seen = g_save.zones_seen;
    g->finds = g_save.finds;
    g->secrets = g_save.secrets;
    g->shared = g_save.shared;
    g->lamp_started = g_save.lamp_started;
    g->lamp_warned = g_save.lamp_warned;
    return 1;
}

void save_tick(Game *g) {
    if (!g_save_on) return;
    if (g_save_wait) { --g_save_wait; return; }
    g_save_wait = 30;                           /* about once a second  */
    /* Never in the middle of a chase: a flash write may cost a frame. */
    if (g->lamp.state == AI_SEE || g->lamp.state == AI_CHASE) return;
    save_capture(g);
    uint32_t h = save_hash();
    if (h == g_save_hash) return;
    int r = prg32_save_write(G2007_SAVE_SLOT, G2007_SAVE_SCHEMA, &g_save, sizeof(g_save));
    if (r == 0) {
        g_save_hash = h;
        g_save_continue = (uint8_t)!g_save.finished;
    } else if (r != PRG32_SAVE_ERR_BUSY && r != PRG32_SAVE_ERR_IO) {
        g_save_on = 0;                          /* no store, or no room */
    }
}
