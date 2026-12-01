---
name: studio-check
description: Verify a Muse Factory change end to end - run the unit tests, then open Muse Studio in the browser pane on a sandbox port that can never reach the real Muse accounts. Use before saying a factory/ or web/ change is done, or when asked to "xem thử", "chạy thử Studio", "test giao diện".
---

# Studio check

1. **Unit tests** (must pass before anything else):
   `PYTHONPATH="factory;factory/tests" PYTHONIOENCODING=utf-8 python -m unittest discover -s factory/tests`
   Run one module while iterating: `... python -m unittest test_kinds`.
2. **JS syntax**: `node --check factory/muse_factory/web/<file>.js` for every edited script.
3. **Preview**: `preview_start` with the `studio-preview` entry of `.claude/launch.json`.
   - It sets a dummy `MUSE2API_KEY` (Studio refuses to start without one) and points
     `MUSE_FACTORY_SERVER` at a dead port, so nothing renders and no real account is used.
     Never point the preview at 127.0.0.1:18610 (the user's real muse2api).
   - Data goes to this checkout's `output/` (gitignored). Delete test characters/films you made.
   - The page caches `/static/*.css`; after a CSS edit reload the stylesheets
     (`link.href += '?v=' + Date.now()`) before judging a screenshot.
   - POSTs need the `X-Studio: 1` header (CSRF guard), e.g. creating a test character with a
     canvas PNG and `"angles": false` so Muse is never called.
4. Check the views you touched at desktop and at phone width (`resize_window` preset mobile,
   then back to desktop). User-facing copy stays Vietnamese.
5. `preview_stop` when done.

Report what you checked and what you could not (anything needing a real Muse render).
