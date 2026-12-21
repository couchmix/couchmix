"""Home shelves, Library filters and Search navigation for the launcher."""
from collections import OrderedDict

from . import itch_ui, library_ui as lib, osk
from .console import PAD_LABELS, Console, dicts

TABS = ("home", "library", "search", "avatar", "gear")
SEARCH_PLACEHOLDER = "Search catalog or enter owner/repo"


def catalog_loading(query):
    return "Searching catalog…" if query else "Loading catalog…"


class LauncherMenus(Console):
    def __init__(self, *args, **kwargs):
        self.first_shelf = 0
        self.shelf_positions = {}
        self.shelf = 0
        self.item_index = 0
        self.search_keys = osk.Keyboard()
        self.search_from = "home"
        self.repo_search = False
        self.search_query = ""
        self.search_results = []
        self.search_status = ""
        self.discover = []
        self.discover_status = ""
        self.search_pending = set()
        self.search_cursors = {}
        self.search_invalidated = set()
        self.cover_pending = set()
        self.cover_cache = OrderedDict()
        self.editing_search = False
        self.search_field = True
        super().__init__(*args, **kwargs)

    def to_home(self):
        self.first_shelf = self.shelf = self.item_index = 0
        super().to_home()

    def clear_discovery(self):
        self.search_keys = osk.Keyboard()
        self.search_query = self.search_status = self.discover_status = ""
        self.search_results, self.discover = [], []
        self.search_pending.clear()
        self.search_cursors.clear()
        self.search_invalidated.clear()
        self.cover_cache.clear()
        self.cover_pending.clear()
        self.shelf_positions.clear()

    def refresh_discovery(self):
        if "" in self.search_pending:
            self.search_invalidated.add("")
        else:
            self.request_search("")

    def request_search(self, query, cursor=None):
        if self.restricted or query in self.search_pending:
            return
        args = {"providers": True} if self.itch_enabled else {}
        if cursor:
            args["cursor"] = cursor
        if self.sup.send(cmd="github_search", query=query, **args):
            self.search_pending.add(query)
            if cursor:
                self.search_cursors[query] = cursor
        elif query:
            self.search_status = "The console is offline."
        else:
            self.discover_status = "The console is offline."

    def on_library(self, msg):
        # Wait for local capability discovery. A legacy cold GitHub request
        # would otherwise keep cached itch.io results waiting on that network.
        first = not self.has_library
        previous = self.itch_enabled
        super().on_library(msg)
        if self.has_library and (first or previous != self.itch_enabled):
            self.refresh_discovery()
            if self.screen == "search" and self.search_query:
                self.request_search(self.search_query)

    def on_sup_down(self):
        super().on_sup_down()
        self.search_pending.clear()
        self.search_cursors.clear()
        self.search_invalidated.clear()
        self.cover_pending.clear()
        self.discover_status = self.search_status = "The console is offline."

    def catalog_changed(self, generation, provider="github"):
        if self.restricted or type(generation) is not int or provider not in ("github", "itch"):
            return
        if provider == "itch":
            if not self.itch_enabled or generation < self.itch_generation:
                return
            self.itch_generation = generation
        elif generation < self.catalog_generation:
            return
        else:
            self.catalog_generation = generation
        queries = [""]
        if self.search_query and "/" not in self.search_query and (
                self.screen == "search" or self.screen == "game" and self.page_from == "search"):
            queries.append(self.search_query)
        for query in queries:
            # Only one search per query may be in flight. Coalesce changes until it finishes.
            if query in self.search_pending:
                self.search_invalidated.add(query)
            else:
                self.request_search(query)
        if self.screen == "game" and self.page and self.page.startswith(provider + ":"):
            if provider == "github":
                self.clear_support()
            elif self.page_identity and "generation" in self.page_identity:
                if (self.page_identity["generation"] == generation
                        and self.page in self.pending.get("game", ())):
                    # A worker may have already requested the new page.
                    return
                self.page_identity = {**self.page_identity, "generation": generation}
                # The supervisor revalidates the operation before notifying us
                # and sends a scoped error on withdrawal or expiry. Requesting
                # a new page here would invalidate a surviving operation.
                if self.itch_flow and self.itch_flow["id"] == self.page:
                    return
                self.page_rec["itch_actions"] = []
            else:
                return
            self.send_game_cmd("game", self.page)

    def retire_listing(self, gid):
        if self.restricted:
            return
        # Direct lookup and the installed library stay available after a transfer.
        self.discover = [r for r in self.discover if r["id"] != gid]
        if "/" not in self.search_query:
            self.search_results = [r for r in self.search_results if r["id"] != gid]
            if not self.search_results:
                self.search_field = True
        if self.page == gid and self.page_identity:
            self.close_game()
        address = "itch:creator/project" if gid and gid.startswith("itch:") else "owner/repo"
        self.say(f"This listing changed. Enter {address} in Search to look it up again.")

    def on_sup(self, msg):
        if msg.get("event") == "hardware_changed":
            super().on_sup(msg)
            if self.has_library:
                self.refresh_discovery()
                if self.search_query and (self.screen == "search" or self.screen == "game" and self.page_from == "search"):
                    if self.search_query in self.search_pending:
                        self.search_invalidated.add(self.search_query)
                    else:
                        self.request_search(self.search_query)
            return
        if msg.get("event") == "catalog_changed":
            return self.catalog_changed(msg.get("catalog_generation"), msg.get("provider", "github"))
        if msg.get("error") == "catalog_refresh" and (
                msg.get("reply_to") in ("game", "check_update") or msg.get("event") == "itch_detail"):
            if (type(msg.get("request_id")) is int and msg["request_id"] == self.page_request
                    and self.page == msg.get("id") and (self.page or "").startswith("itch:")):
                if msg.get("reply_to"):
                    self.replied(msg["reply_to"], self.page)
                self.catalog_changed(msg.get("itch_generation"), "itch")
            return
        if (msg.get("error") == "catalog_mismatch"
                and msg.get("reply_to") in ("game", "check_update", "download", "update")):
            if msg.get("request_id") in (None, self.page_request):
                gid = self.replied(msg["reply_to"], msg.get("id"))
                self.retire_listing(gid)
            return
        if (msg.get("event") == "download" and isinstance(msg.get("error"), dict)
                and msg["error"].get("kind") == "catalog_mismatch"):
            self.downloads.pop(msg.get("id"), None)
            self.retire_listing(msg.get("id"))
            self.refresh_library()
            return
        if msg.get("reply_to") == "github_cover":
            key = msg.get("id"), msg.get("ref")
            if all(isinstance(part, str) for part in key) and key in self.cover_pending:
                self.cover_pending.discard(key)
                # Missing artwork is also cached; don't retry it on every repaint.
                self.cover_cache[key] = (msg.get("cover_file") if msg.get("ok") else None, self.clock())
                if self.page_rec and key == (self.page, self.page_rec.get("cover_ref")):
                    self.page_rec = self.with_cover(self.page_rec)
                while len(self.cover_cache) > 128:
                    self.cover_cache.popitem(last=False)
            return
        if msg.get("reply_to") == "github_search":
            query = msg.get("query")
            if not isinstance(query, str) or query not in self.search_pending:
                return
            self.search_pending.remove(query)
            previous = self.search_cursors.pop(query, None)
            if self.restricted or self.lock_pending:
                return
            if query in self.search_invalidated:
                self.search_invalidated.remove(query)
                if query in ("", self.search_query):
                    self.request_search(query)
                return
            pair = msg.get("generations")
            if "/" not in query and isinstance(pair, dict):
                gh, itch = pair.get("github"), pair.get("itch")
                if (type(gh) is not int or type(itch) is not int
                        or gh < self.catalog_generation or itch < self.itch_generation):
                    return
                self.catalog_generation, self.itch_generation = gh, itch
            generation = msg.get("catalog_generation")
            if "/" not in query and type(generation) is int:
                if generation < self.catalog_generation:
                    return
                self.catalog_generation = generation
            rows = []
            for result in dicts(msg.get("games")):
                gid = result.get("id")
                if isinstance(gid, str) and (gid.startswith("github:") or
                                             self.itch_enabled and gid.startswith("itch:")):
                    # Whether a search result is installed comes from the live library.
                    rows.append({**result, "state": "not_installed", "tag": None})
            if previous and not msg.get("restarted") and query in ("", self.search_query):
                rows = (self.discover if query == "" else self.search_results) + rows
            direct = "/" in query
            itch_query = query.lower().startswith("itch:")
            status = "" if rows else ("No games found at that itch.io address." if itch_query else
                                      "No games found at that GitHub address." if direct else
                                      "No matching catalog games." if query else "No games in the catalog yet.")
            if msg.get("ok") and not direct and msg.get("loading") is True:
                status = catalog_loading(query)
            elif not msg.get("ok"):
                fallback = "GitHub lookup failed. Try again." if direct else "Catalog unavailable. Try again."
                if itch_query:
                    status = (itch_ui.error_message(msg) if msg.get("error") in itch_ui.ERRORS
                              else "Check the address. Use itch:creator/project for a public Couchmix build.")
                else:
                    status = self.safe_text(msg.get("detail") or fallback, 200)
            if not query:
                self.discover, self.discover_status = rows, status
            if query == self.search_query:
                self.search_results, self.search_status = rows, status
                if not rows:
                    self.search_field = True
            cursor = msg.get("cursor")
            if (self.itch_enabled and msg.get("ok") and rows and query in ("", self.search_query)
                    and isinstance(cursor, str) and 0 < len(cursor) <= 128 and cursor != previous):
                self.request_search(query, cursor)
            return
        super().on_sup(msg)
        if self.screen == "shelves" and self.shelf >= len(self.collections()):
            self.to_home()

    def game_rec(self, gid):
        rec = super().game_rec(gid)
        if rec:
            return rec
        listing = next((g for group in (self.search_results, self.discover) for g in group if g["id"] == gid), None)
        return self.with_cover(listing)

    def press_bar(self, action):
        if action in ("left", "right"):
            tabs = tuple(t for t in TABS if t != "search" or not self.restricted)
            i = tabs.index(self.bar)
            j = max(0, min(len(tabs) - 1, i + (1 if action == "right" else -1)))
            if j != i:
                self.focus_tab(tabs[j])
                self.log("focus_moved", screen=self.screen, **{"from": tabs[i], "to": tabs[j]})
        elif action in ("down", "back") and self.bar in ("home", "search"):
            self.browsing_tabs = False
            self.bar = None
            if action == "back":
                self.to_home()
        elif action == "confirm" and self.bar in ("home", "search"):
            target = self.bar
            self.to_home()
            if target == "search":
                self.start_search()
        elif self.bar not in ("home", "search"):
            super().press_bar(action)

    def start_search(self, repo=False):
        if self.restricted:
            return
        if self.screen != "search":
            self.search_from = self.screen
        self.repo_search = repo
        self.search_field = True
        self.editing_search = repo
        self.search_keys = osk.Keyboard()
        self.search_query, self.search_results, self.search_status = "", self.discover, self.discover_status
        self.item_index = 0
        self.set_screen("search")
        if not self.discover and not repo:
            self.request_search("")

    def submit_search(self):
        query = self.search_keys.value()
        if query.lower().startswith("itch:") and not self.itch_enabled:
            self.search_status = "Update the console to look up itch.io games."
            self.search_results = []
            self.search_field, self.editing_search = True, False
            return
        if self.repo_search and (query.count("/") not in (1, 2) or not all(query.split("/")) or " " in query):
            self.search_status = "Enter owner/repo or owner/repo/slug."
            self.search_results = []
            self.search_field, self.editing_search = True, False
            return
        self.search_query = query
        self.editing_search = False
        self.search_field = False
        self.item_index, self.search_results, self.search_status = 0, [], ""
        self.request_search(query)

    def listed(self, rows):
        # A local record can overlay the tile, but never supplies its reviewed identity.
        owned = {g["id"]: g for g in self.games}
        return [(("game", r["id"]), {**owned[r["id"]], "catalog_identity": r.get("catalog_identity")}
                 if r["id"] in owned else r) for r in rows]

    def collections(self):
        games = self.game_items()
        recent = any(g.get("last_played") or key == self.paused_key() for key, g in games)
        first = "Continue Playing" if recent else "Library"
        if self.empty_library() and not self.restricted:
            first = "Get started"
        rows = [(first, self.row_items())]
        if games and recent:
            rows.append(("Library", games))
        if not self.restricted:
            rows.append(("Discover", self.listed(self.discover)))
        dev = [(key, game) for key, game in games if key[1].startswith("dev:")]
        if dev:
            rows.append(("Local Dev", dev))
        return rows

    def entries(self, shelf):
        if self.screen == "search":
            return self.listed(self.search_results)
        rows = self.collections()
        return rows[min(shelf, len(rows) - 1)][1]

    def listing_label(self, entries, index):
        if not self.itch_enabled or self.restricted or not entries or not 0 <= index < len(entries):
            return ""
        key, rec = entries[index]
        if not rec or key[0] != "game":
            return ""
        if key[1].startswith("itch:"):
            source, creator = "itch.io", rec.get("creator") or ""
        elif key[1].startswith("github:"):
            source, creator = "GitHub", key[1][7:].split("/")[0]
        else:
            return ""
        return self.safe_text(f"{source} · {creator}" if creator else source, 100)

    def with_cover(self, rec, *, request=False):
        """Use the same cached artwork on the shelf and its game page."""
        if not rec or rec.get("cover_file") or not isinstance(rec.get("cover_ref"), str):
            return rec
        cover = rec["id"], rec["cover_ref"]
        cached = self.cover_cache.get(cover)
        if cached and self.clock() - cached[1] < 600:
            self.cover_cache.move_to_end(cover)
            return {**rec, "cover_file": cached[0]}
        if (request and not self.restricted and self.sup.up and len(self.cover_pending) < 4
                and cover not in self.cover_pending and self.sup.send(cmd="github_cover", id=cover[0], ref=cover[1])):
            self.cover_pending.add(cover)
        return rec

    def cards(self, entries, covers_visible=False):
        return [self.tile(key, self.with_cover(rec, request=covers_visible)) for key, rec in entries]

    def shelf_hint(self, title, entry, card):
        """Describe what confirm and Start do on this shelf for the active pad."""
        key, rec = entry
        name = card["name"]
        layout = self.pad_layout()
        hint = {"button": self.glyph("A", layout), "label": name}
        if key[0] == "all":
            hint["label"] = "Open library"
        elif key[0] == "game":
            if title == "Discover":
                verb = "View"
            elif key == self.paused_key() and not self.resume_locked:
                if self.quitting():
                    return {}
                verb = "Resume"
            elif lib.state_of(rec, self.downloads.get(key[1])) == "installed" and key[1] not in self.blocked:
                verb = "Play"
            else:
                verb = "View"
            hint["label"] = f"{verb} {name}"
            if self.screen == "home" and self.option_items(key):
                hint["options"] = PAD_LABELS.get(layout, PAD_LABELS["xbox"])["start"]
        return hint

    def home_view(self):
        # Save the selected place once the library has restored it.
        focus = self.row_index()
        if self.place_pending is None:
            self.keep_place()
        if self.screen in ("home", "shelves") and not self.pmenu:
            collections = self.collections()
            self.shelf = min(self.shelf, len(collections) - 1)
            current = 0 if self.screen == "home" else self.shelf
            self.first_shelf = max(current - 1, min(self.first_shelf, current))
            rows, hint = [], {}
            for i, (title, entries) in enumerate(collections):
                selected = focus if i == 0 else self.item_index if i == current else self.shelf_positions.get(i, 0)
                selected = min(selected, max(0, len(entries) - 1))
                first = selected // 6 * 6
                status = ""
                if self.restricted and self.empty_library():
                    status = "Ask a parent to add games."
                if title == "Discover":
                    status = "Loading catalog…" if "" in self.search_pending else self.discover_status
                cards = self.cards(entries[first:first + 6], self.first_shelf <= i <= self.first_shelf + 2)
                listing = self.listing_label(entries, selected) if title == "Discover" and current == i else ""
                rows.append(dict(title=title, cards=cards, index=selected - first, status=status, listing=listing))
                if i == current and cards:
                    hint = self.shelf_hint(title, entries[selected], cards[selected - first])
            return {"browse": dict(rows=rows, current=current, first=self.first_shelf, hint=hint)}
        if self.screen != "search":
            return {}
        entries = self.entries(self.shelf)
        self.item_index = min(self.item_index, max(0, len(entries) - 1))
        first = self.item_index // 6 * 6
        direct = "/" in self.search_query
        title = "GitHub results" if direct else "Catalog results" if self.search_query else "Discover"
        loading = "Looking up GitHub repository…" if direct else catalog_loading(self.search_query)
        if self.search_query.lower().startswith("itch:"):
            title, loading = "itch.io results", "Looking up itch.io project…"
        elif entries and self.search_status == loading:
            title = loading
        listing = self.listing_label(entries, self.item_index)
        if listing:
            title += "   ·   " + listing
        status = loading if self.search_query in self.search_pending and not entries else self.search_status
        kb = self.search_keys
        key = kb.focused()
        cards = self.cards(entries[first:first + 6], not self.editing_search)
        return {"browse": dict(title=title, cards=cards, index=self.item_index - first,
                               count=len(entries), query=kb.text, before=kb.before(), status=status,
                               placeholder=("Search catalog, owner/repo or itch:creator/project" if self.itch_enabled else
                                            "Enter owner/repo or owner/repo/slug" if self.repo_search else SEARCH_PLACEHOLDER),
                               field=self.search_field, editing=self.editing_search,
                               keyRow=key.row if key else osk.FIELD, keyCol=key.col if key else -1, shift=kb.shift)}

    def press_home(self, action):
        if self.screen not in ("shelves", "search"):
            if self.screen == "home" and not self.bar and action == "down" and len(self.collections()) > 1:
                self.shelf = 1
                self.item_index = self.shelf_positions.get(1, 0)
                return self.set_screen("shelves")
            if self.screen == "home" and not self.bar and action == "up":
                self.log("focus_moved", screen="home", **{"from": self.row_index(), "to": "home"})
                return self.focus_tab("home")
            return super().press_home(action)
        search = self.screen == "search"
        if search and self.editing_search:
            return self.press_search_keys(action)
        if search and self.search_field:
            if self.edit_search_field(action):
                return
            if action == "start":
                return self.submit_search()
            if action == "confirm":
                self.editing_search = True
            elif action == "down" and self.search_results:
                self.search_field = False
            elif action == "up":
                self.focus_tab("search")
            elif action == "back":
                self.set_screen(self.search_from)
            return
        items = self.entries(self.shelf)
        if action in ("left", "right"):
            self.item_index = max(0, min(len(items) - 1, self.item_index + (1 if action == "right" else -1)))
        elif action in ("confirm", "start") and items:
            key, rec = items[min(self.item_index, len(items) - 1)]
            if action == "confirm" and self.screen == "shelves" and self.collections()[self.shelf][0] != "Discover":
                self.choose(key)
            else:
                self.open_game(key[1], catalog_identity=rec.get("catalog_identity"))
        elif search and action == "up":
            self.search_field = True
        elif search and action == "back" and self.search_keys.text:
            self.start_search()
        elif action == "back":
            self.to_home()
        elif self.screen == "shelves" and action in ("up", "down"):
            self.shelf_positions[self.shelf] = self.item_index
            self.shelf = max(0, min(len(self.collections()) - 1, self.shelf + (1 if action == "down" else -1)))
            self.item_index = self.shelf_positions.get(self.shelf, 0)
            if not self.shelf:
                self.set_screen("home")

    def typing(self):
        if self.pin or self.review:
            return False
        if self.screen == "search" and self.search_field and not self.browsing_tabs:
            return self.at_screens() and not (self.dialog_key() or self.power_menu)
        return super().typing()

    def type_text(self, text, paste=False):
        if self.screen == "search" and self.typing():
            self.editing_search = True
            self.search_keys.type_text(text, paste)
            self.search_keys.focus_field()
            self.item_index = 0
        else:
            super().type_text(text, paste)

    def text_kb(self):
        if self.screen == "search" and self.search_field:
            return self.search_keys
        return super().text_kb()

    def caret_home_end(self, end):
        if self.screen == "search":
            if end:
                self.search_keys.caret_end()
            else:
                self.search_keys.caret_home()
        else:
            super().caret_home_end(end)

    def edit_search_field(self, action):
        kb = self.search_keys
        if action == "delete":
            kb.delete()
        elif action == "x":
            kb.backspace()
        elif action in ("lb", "rb"):
            kb.caret(-1 if action == "lb" else 1)
        elif not self.editing_search and action in ("left", "right"):
            kb.caret(-1 if action == "left" else 1)
        else:
            return False
        kb.focus_field()
        return True

    def press_search_keys(self, action):
        kb = self.search_keys
        moves = osk.MOVES
        if self.edit_search_field(action):
            return
        if action in moves:
            kb.move(*moves[action])
        elif action == "start" or (action == "confirm" and kb.press() == "submit"):
            self.submit_search()
        elif action == "back":
            self.editing_search = False
            if self.repo_search and not kb.text:
                self.set_screen(self.search_from)
        elif action == "y":
            kb.toggle_shift()
        self.item_index = 0
