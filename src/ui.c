/*
 * User interface: HUD, panels and screens, submitted as overlay ops that the
 * renderer composes into its strips with the cartridge's own font (identical
 * on the ESP32-C6 firmware, QEMU, PRG32-QT and PRG32-iOS; no host text or
 * rectangle calls). The first-person view stays dominant: the play HUD is a
 * tiny objective, a torch icon and short-lived prompts. Colours are named
 * entries of the cartridge palette (PAL_*, installed by render_init).
 * Panels darken the scene behind them instead of hiding it.
 */
#include "game.h"
#include "save.h"
#include "renderer.h"
#include "fixed.h"

#define C_BLACK PAL_INK
#define C_WHITE PAL_TEXT
#define C_BORDER PAL_BORDER
#define C_ACCENT PAL_ACCENT
#define C_DIM PAL_DIM
#define C_HIST PAL_HIST
#define C_FICTION PAL_FICTION
#define C_DANGER PAL_DANGER
#define C_PANEL UI_SHADOW     /* text on translucent panels: drop shadow */
#define C_HUD UI_SHADOW       /* text on the textured HUD bands          */

static void text(int x, int y, const char *s, uint8_t fg, uint8_t bg) {
    render_ui_text(x, y, s, 40, fg, bg);
}

static int text_len(const char *s) {
    int n = 0;
    while (s[n] && s[n] != '\n') ++n;
    return n;
}

static void text_center(int y, const char *s, uint8_t fg, uint8_t bg) {
    text((G2007_SCREEN_W - 8 * text_len(s)) / 2, y, s, fg, bg);
}

/* Multi-line text; returns the y below the last line. */
static int text_lines(int x, int y, const char *s, uint8_t fg, uint8_t bg, int center) {
    char line[41];
    while (*s) {
        int n = 0;
        while (s[n] && s[n] != '\n' && n < 40) {
            line[n] = s[n];
            ++n;
        }
        line[n] = 0;
        if (n) {
            if (center) text_center(y, line, fg, bg);
            else text(x, y, line, fg, bg);
        }
        s += n;
        if (*s == '\n') ++s;
        y += 10;
    }
    return y;
}

/* Translucent panel: the scene shows through, darkened to 4/16, inside a
 * thin amber frame with gold corners. */
static void panel(int x, int y, int w, int h) {
    render_ui_dim(x + 1, y + 1, w - 2, h - 2, 4);
    render_ui_rect(x, y, w, 1, C_BORDER);
    render_ui_rect(x, y + h - 1, w, 1, C_BORDER);
    render_ui_rect(x, y, 1, h, C_BORDER);
    render_ui_rect(x + w - 1, y, 1, h, C_BORDER);
    render_ui_rect(x, y, 6, 2, C_ACCENT);
    render_ui_rect(x + w - 6, y + h - 2, 6, 2, C_ACCENT);
}

/* Append an unsigned decimal number. */
static char *put_num(char *p, uint32_t v, int min_digits) {
    char tmp[10];
    int n = 0;
    do { tmp[n++] = (char)('0' + v % 10); v /= 10; } while (v && n < 10);
    while (n < min_digits) tmp[n++] = '0';
    while (n) *p++ = tmp[--n];
    *p = 0;
    return p;
}

static char *put_str(char *p, const char *s) {
    while (*s) *p++ = *s++;
    *p = 0;
    return p;
}

static void torch_icon(const Game *g) {
    int x = 296, y = 4;
    render_ui_rect(x, y + 2, 10, 6, C_DIM);
    render_ui_rect(x + 10, y, 3, 10, C_DIM);
    if (g->player.light) {
        uint8_t c = g->player.boost_ticks ? C_WHITE : C_ACCENT;
        render_ui_rect(x + 13, y + 1, 2, 8, c);
        render_ui_rect(x + 15, y - 1, 3, 12, PAL_GLOW_MID);
    }
}

static void draw_play_hud(Game *g) {
    /* Top band (rows 0..15): objective, players, torch. */
    text(4, 4, str(game_objective(g)), C_DIM, C_HUD);
    torch_icon(g);
    if (g->remote_count) {
        char buf[24];
        char *p = put_str(buf, str(S_MP_PLAYERS));
        *p++ = ' ';
        put_num(p, (uint32_t)g->remote_count + 1, 1);
        int x = 288 - 8 * text_len(buf);
        text(x, 4, buf, C_HIST, C_HUD);
        if (g->self_tint) render_ui_rect(x - 9, 5, 6, 6, g->self_tint);   /* our jacket */
    }
    if (g->wall_progress) {
        int w = (int)g->wall_progress * 120 / (4000 / G2007_TICK_MS);
        if (w > 120) w = 120;
        render_ui_rect(98, 158, 124, 8, C_BORDER);
        render_ui_rect(100, 160, 120, 4, C_BLACK);
        render_ui_rect(100, 160, w, 4, C_ACCENT);
    }
    if (g->toast_ticks) {
        char buf[80];
        char *p = put_str(buf, str(g->toast_a));
        if (g->toast_b != S_NONE) {
            *p++ = ' ';
            put_str(p, str(g->toast_b));
        }
        text_center(179, buf, C_WHITE, C_HUD);       /* bottom band (rows 176..199) */
    }
    if (g->target.kind != TGT_NONE) text_center(189, str(g->target.prompt), C_ACCENT, C_HUD);
}

/* ---- Automap ---------------------------------------------------------- */

#define MAP_X0 56
#define MAP_Y0 46
#define MAP_W 208
#define MAP_H 100

static int32_t s_map_minx, s_map_miny, s_map_scale;   /* scale: Q8 px per cm */

static void map_fit(void) {
    if (s_map_scale) return;
    int32_t x0 = 0x7FFF, y0 = 0x7FFF, x1 = -0x7FFF, y1 = -0x7FFF;
    for (int v = 0; v < MAP_VERTEX_COUNT; ++v) {
        x0 = fx_min(x0, g_map_vertices[v].x); x1 = fx_max(x1, g_map_vertices[v].x);
        y0 = fx_min(y0, g_map_vertices[v].y); y1 = fx_max(y1, g_map_vertices[v].y);
    }
    /* The galleria runs along world y: the map turns it a quarter turn so
     * it fills the wide frame (world y -> screen x, world x -> screen y). */
    int32_t sx = MAP_W * 256 / fx_max(y1 - y0, 1), sy = MAP_H * 256 / fx_max(x1 - x0, 1);
    s_map_scale = fx_max(fx_min(sx, sy), 1);
    /* centre the drawing in the frame */
    s_map_miny = y0 - ((MAP_W * 256 / s_map_scale) - (y1 - y0)) / 2;
    s_map_minx = x0 - ((MAP_H * 256 / s_map_scale) - (x1 - x0)) / 2;
}

static int map_sx(int32_t x, int32_t y) { (void)x; return MAP_X0 + (int)(((y - s_map_miny) * s_map_scale) >> 8); }
static int map_sy(int32_t x, int32_t y) { (void)y; return MAP_Y0 + (int)(((x - s_map_minx) * s_map_scale) >> 8); }

static void draw_map(Game *g) {
    map_fit();
    uint32_t known = g->visited | g_render_seen;
    int provisional = inv_find_type(&g->player.pack, ITEM_MAP) >= 0;
    for (int s = 0; s < MAP_SECTOR_COUNT; ++s) {
        int seen = (known >> s) & 1u;
        if (!seen && !provisional) continue;
        const MapSector *sec = &g_map_sectors[s];
        for (int w = 0; w < sec->wall_count; ++w) {
            const MapWall *wall = &g_map_walls[sec->first_wall + w];
            /* portals between known sectors are not walls; draw the solid
             * ones (and doors) once, from this side */
            if (wall->neighbor >= 0 && wall->door == DOOR_NONE) continue;
            if (wall->neighbor >= 0 && wall->neighbor < s &&
                (provisional || ((known >> wall->neighbor) & 1u)))
                continue;                       /* already drawn from there */
            const MapVertex *a = &g_map_vertices[wall->v0], *b = &g_map_vertices[wall->v1];
            uint8_t c = !seen ? PAL_MAP_SEEN : (wall->door != DOOR_NONE ? C_ACCENT : PAL_MAP_WALL);
            render_ui_line(map_sx(a->x, a->y), map_sy(a->x, a->y), map_sx(b->x, b->y), map_sy(b->x, b->y), c);
        }
    }
    for (int i = 0; i < g->remote_count; ++i) {
        const Remote *r = &g->remotes[i];
        render_ui_rect(map_sx(r->x, r->y) - 1, map_sy(r->x, r->y) - 1, 3, 3, r->tint);
    }
    const Player *p = &g->player;
    int32_t px = p->body.x >> 8, py = p->body.y >> 8;
    int mx = map_sx(px, py), my = map_sy(px, py);
    render_ui_line(mx, my, mx + ((fx_sin(p->angle) * 7) >> FX_SHIFT),
                   my + ((fx_cos(p->angle) * 7) >> FX_SHIFT), PAL_MAP_ME);
    render_ui_rect(mx - 1, my - 1, 3, 3, PAL_MAP_ME);
    if (!known && !provisional) text_center(92, str(S_MAP_UNKNOWN), C_DIM, C_PANEL);
    text_center(148, str(provisional ? S_MAP_LEGEND : S_MAP_HELP), C_BORDER, C_PANEL);
}

static void draw_inventory(Game *g) {
    panel(48, 24, 224, 152);
    if (!g->archive_only) {
        text_center(30, str(S_INV_TABS), C_BORDER, C_PANEL);
        /* underline the current tab */
        const char *tabs = str(S_INV_TABS);
        int n = text_len(tabs), x0 = (G2007_SCREEN_W - 8 * n) / 2, word = 0, start = -1;
        for (int i = 0; i <= n; ++i) {
            int letter = i < n && tabs[i] != ' ' && tabs[i] != '<' && tabs[i] != '>';
            if (letter && start < 0) start = i;
            if (!letter && start >= 0) {
                if (word == g->inv_page) render_ui_rect(x0 + 8 * start, 39, 8 * (i - start), 1, C_ACCENT);
                ++word;
                start = -1;
            }
        }
    } else {
        text_center(30, str(S_MENU_ARCHIVE), C_BORDER, C_PANEL);
    }
    if (g->inv_page == 0) {
        text_center(48, str(S_INV_TITLE), C_ACCENT, C_PANEL);
        int count = inv_count(&g->player.pack);
        for (int i = 0; i < BACKPACK_SLOTS; ++i) {
            int y = 66 + i * 14;
            uint8_t item = g->player.pack.slot[i];
            if (item == INV_EMPTY) {
                if (count) text(84, y, "-", C_DIM, C_PANEL);
                continue;
            }
            if (i == g->inv_sel) render_ui_dim(64, y - 2, 192, 12, 9);
            text(68, y, i == g->inv_sel ? ">" : " ", C_ACCENT, C_PANEL);
            text(84, y, str(S_N_NOTEBOOK + g_world.items[item].type - ITEM_NOTEBOOK),
                 i == g->inv_sel ? C_WHITE : C_DIM, C_PANEL);
        }
        if (!count) text_center(66, str(S_INV_EMPTY), C_DIM, C_PANEL);
        text_center(152, str(g->inv_confirm ? S_INV_CONFIRM : S_INV_HELP), C_BORDER, C_PANEL);
        text_center(163, str(S_INV_PAGE_HELP), C_DIM, C_PANEL);
    } else if (g->inv_page == 1) {
        for (int a = 0; a < ARC_COUNT; ++a) {
            int y = 50 + a * 13;
            int open = (g->archive >> a) & 1;
            uint8_t c = !open ? C_DIM : (a == ARC_FICTION ? C_FICTION : C_HIST);
            text(60, y, a == g->arc_sel ? ">" : " ", C_ACCENT, C_PANEL);
            text(76, y, open ? str(S_A0_TITLE + 2 * a) : str(S_L_LOCKED), c, C_PANEL);
        }
        text_center(152, str(S_ARC_HELP), C_BORDER, C_PANEL);
    } else {
        draw_map(g);
    }
}

static void draw_swap(Game *g) {
    panel(48, 24, 224, 152);
    text_center(32, str(S_BACKPACK_FULL), C_FICTION, C_PANEL);
    char buf[48];
    char *p = put_str(buf, str(S_SWAP_NEW));
    *p++ = ' ';
    put_str(p, str(S_N_NOTEBOOK + g_world.items[g->swap_target].type - ITEM_NOTEBOOK));
    text_center(46, buf, C_ACCENT, C_PANEL);
    text_center(60, str(S_SWAP_HELP), C_DIM, C_PANEL);
    for (int i = 0; i < BACKPACK_SLOTS; ++i) {
        uint8_t item = g->player.pack.slot[i];
        if (item == INV_EMPTY) continue;
        int y = 76 + i * 13;
        text(68, y, i == g->inv_sel ? ">" : " ", C_ACCENT, C_PANEL);
        text(84, y, str(S_N_NOTEBOOK + g_world.items[item].type - ITEM_NOTEBOOK),
             i == g->inv_sel ? C_WHITE : C_DIM, C_PANEL);
    }
    text_center(152, str(S_SWAP_KEYS), C_BORDER, C_PANEL);
}

static void draw_read(Game *g) {
    panel(4, 30, 312, 140);
    render_ui_rect(40, 48, 240, 1, C_BORDER);
    text_center(38, str(g->read_title), C_ACCENT, C_PANEL);
    int y = 52;
    if (g->read_label != S_NONE) {
        text_center(y, str(g->read_label), g->read_label == S_L_FICTION ? C_FICTION : C_HIST, C_PANEL);
        y += 14;
    }
    text_lines(12, y, str(g->read_body), C_WHITE, C_PANEL, 0);
    text_center(156, str(S_READ_HELP), C_BORDER, C_PANEL);
}

static void draw_stats(Game *g) {
    int y = 92;
    static const uint8_t labels[6] = {S_ST_PLACES, S_ST_FINDS, S_ST_ARCHIVE, S_ST_SECRETS,
                                      S_ST_SHARED, S_ST_TIME};
    uint32_t hist = 0;
    for (int a = 0; a < ARC_FICTION; ++a) hist += (g->archive >> a) & 1u;
    uint32_t zones = 0;
    for (int z = 0; z < ZONE_COUNT; ++z) zones += (g->zones_seen >> z) & 1u;
    uint32_t secs = g->play_ticks * G2007_TICK_MS / 1000;
    for (int i = 0; i < 6; ++i, y += 12) {
        char buf[16];
        char *p = buf;
        switch (i) {
        case 0: p = put_num(p, zones, 1); p = put_str(p, "/"); put_num(p, ZONE_COUNT, 1); break;
        case 1: put_num(p, g->finds, 1); break;
        case 2: p = put_num(p, hist, 1); p = put_str(p, "/"); put_num(p, ARC_FICTION, 1); break;
        case 3: put_num(p, g->secrets, 1); break;
        case 4: put_num(p, g->shared, 1); break;
        default: p = put_num(p, secs / 60, 2); p = put_str(p, ":"); put_num(p, secs % 60, 2); break;
        }
        text(40, y, str(labels[i]), C_DIM, C_PANEL);
        text(232, y, buf, C_WHITE, C_PANEL);
    }
}

void ui_draw(Game *g) {
    render_ui_reset();
    switch (g->state) {
    case GS_TITLE:
        /* the vehicle hall drifts behind a translucent title card */
        panel(32, 34, 256, 132);
        text_center(46, str(S_TITLE), C_ACCENT, C_PANEL);
        text_center(62, str(S_SUBTITLE), C_WHITE, C_PANEL);
        text_center(76, str(S_TITLE_NOTE), C_DIM, C_PANEL);
        {
            /* CONTINUE heads the menu while an unfinished game is saved. */
            int cont = save_can_continue(), y = cont ? 92 : 100, step = cont ? 12 : 14;
            if (cont) text_center(y, str(S_MENU_CONTINUE), g->menu == 0 ? C_ACCENT : C_DIM, C_PANEL);
            text_center(y + step * cont, str(S_MENU_PLAY), g->menu == cont ? C_ACCENT : C_DIM, C_PANEL);
            text_center(y + step * (cont + 1), str(S_MENU_ARCHIVE), g->menu == cont + 1 ? C_ACCENT : C_DIM, C_PANEL);
            text(100, y + step * g->menu, ">", C_ACCENT, C_PANEL);
        }
        text_center(138, str(S_TITLE_HELP), C_BORDER, C_PANEL);
        text_center(150, str(S_TITLE_HELP2), C_DIM, C_PANEL);
        text(296, 189, str(S_LANG), C_DIM, C_HUD);
        break;
    case GS_INTRO:
        render_ui_page(PAGE_NAPLES);
        render_ui_dim(0, 128, G2007_SCREEN_W, 56, 5);
        text_center(136, str(S_INTRO_PLACE), C_ACCENT, C_PANEL);
        text_lines(0, 154, str(S_INTRO_LINE), C_WHITE, C_PANEL, 1);
        break;
    case GS_PLAY: draw_play_hud(g); break;
    case GS_INVENTORY:
        if (g->archive_only) render_ui_page(PAGE_TUFF);
        draw_inventory(g);
        break;
    case GS_SWAP: draw_swap(g); break;
    case GS_READ:
        if (g->read_return != GS_PLAY) render_ui_page(PAGE_TUFF);
        draw_read(g);
        break;
    case GS_CAUGHT:
        render_ui_dim(0, 16, G2007_SCREEN_W, 160, 3);
        render_ui_rect(0, 70, G2007_SCREEN_W, 60, C_DANGER);
        render_ui_rect(0, 70, G2007_SCREEN_W, 1, C_FICTION);
        render_ui_rect(0, 129, G2007_SCREEN_W, 1, C_FICTION);
        text_lines(0, 82, str(S_C_TEXT), C_WHITE, C_PANEL, 1);
        text_center(110, str(S_C_BACK), C_ACCENT, C_PANEL);
        break;
    case GS_END:
        render_ui_page(PAGE_TUFF);
        text_center(24, str(S_TITLE), C_ACCENT, C_PANEL);
        text_center(42, str(S_SUBTITLE), C_WHITE, C_PANEL);
        text_center(64, str(S_E_REACHED), C_HIST, C_PANEL);
        render_ui_rect(40, 80, 240, 1, C_BORDER);
        draw_stats(g);
        if (g->state_ticks > 2500 / G2007_TICK_MS) text_center(184, str(S_PRESS_A), C_BORDER, C_PANEL);
        break;
    case GS_OUTRO: {
        render_ui_page(PAGE_TUFF);
        text_center(40, str(S_TITLE), C_ACCENT, C_PANEL);
        render_ui_rect(80, 56, 160, 1, C_BORDER);
        static const uint8_t items[3] = {S_OM_ARCHIVE, S_OM_REPLAY, S_OM_GALLERIA};
        for (int i = 0; i < 3; ++i)
            text_center(80 + i * 18, str(items[i]), g->menu == i ? C_ACCENT : C_DIM, C_PANEL);
        text(60, 80 + g->menu * 18, ">", C_ACCENT, C_PANEL);
        break;
    }
    case GS_INFO:
        render_ui_page(PAGE_TUFF);
        text_center(24, str(S_OM_GALLERIA), C_ACCENT, C_PANEL);
        text_lines(16, 50, str(S_INFO_BODY), C_WHITE, C_PANEL, 0);
        text_center(184, str(S_READ_HELP), C_BORDER, C_PANEL);
        break;
    default:
        break;
    }
}
