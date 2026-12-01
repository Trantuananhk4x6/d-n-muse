# Muse Factory

Batch video rendering on Meta Muse (muse.ai). `factory/` is ours; `backend/muse2api/` is a vendored
upstream clone (MIT) — do not edit it, adapt in `factory/` or `backend/compose.yml` instead.

## Map
- `factory/muse_factory/jobs.py` CSV → `JobSpec` (validation, `{col}` placeholders, `spec_hash`)
- `store.py` SQLite state per (batch, job_id): pending → running → done | failed
- `runner.py` loop: fill to `max_inflight`, poll, download, verify, retry; `join_groups`, `write_report`
- `errors.py` `classify(msg)` → RETRY | WAIT_QUOTA | REJECTED | FATAL (upstream errors are Chinese)
- `client.py` stdlib HTTP client for muse2api (`/v1/videos`, `/readyz`, `/admin/accounts`)
- `claude.py` optional `ClaudeWriter` (key in output/claude.json, Tài khoản page): when set, `MuseClient.chat`
  (all text: scripts, identity analysis, captions, plans) goes to Claude via raw HTTP SSE; Muse only renders
- Hàng loạt import: `docs.extract_units` (slide / sheet row / Word block or table row / text line -> item with
  its embedded pictures), `Studio.import_doc` (pictures -> media tray), `batch_ai.ideas` (items -> >=1 prompt each,
  fallback = item text) and `batch_ai.polish` (rewrite, keeps [Ảnh N] tokens); browser sends chunks, in order
- `media.py` ffprobe/ffmpeg; `cli.py` argparse commands; `config.py` defaults < config.toml < .env < env
- `studio.py` local web UI server (127.0.0.1:18620, POST needs `X-Studio: 1`, Host check); runs one
  `Runner` thread per batch sharing `Slots`; `mf studio --lan` (studio-lan.bat) binds 0.0.0.0: wifi guests
  need `/?key=<output/lan-key.txt>` once (cookie `studio_key`), loopback keeps the Host check; front end in `web/` (vanilla JS, Vietnamese copy, Be Vietnam Pro)
- `library.py` JSON store for characters/films (output/characters, output/films), `new_id`
- `characters.py` faces -> 4 angles via Muse images (`make_angles`, `face_refs(size=)` real photo first, its faceqc
  crop `faces[photo]`=`mat-*.jpg` before it on close shots), voice lock (`set_voice`, `voice_from_clip`, `voice_ref`);
  character lock for every view: `find_cast` (names / @names in a prompt), `cast_people` (shared ref budget),
  `lock_block`/`lock_line` (KHOÁ NHÂN VẬT text + [图N] offset; `lock_mode(prompt, body lock_mode)`: "mat" = face
  swap only, "nguoi" = whole person from the photos). Used by films, `long_specs(people=)` (faces on
  EVERY part), Tạo video (`Studio._cast`, body `cast`), Hàng loạt (`build_specs(lock=)`), Kho mẫu remake, Nhạc & Giọng.
  `voice_lock` adds [音频N] + KHOÁ GIỌNG in quick/batch only when the prompt has speech; drawn angles that
  faceqc scored < `ANGLE_MIN` vs the real photos (`angle_scores`, `likeness.check_angles`) are never face refs
- `writer.py` screenwriter: `write_script` (bible then one Muse chat per episode, RULES), `import_script` (keeps dialogue), `rewrite_episode`, `clean_scene` (stable scene ids `s`+6hex, `link` = how a shot joins the previous; LINKS), causal story + complete-beat rules
- `films.py` production: `shot_prompt` modules + tokens ([图1] keyframe/prev frame, faces, [音频1] voice, [视频1] style), `scene_specs` (job `tNN-<sceneId>`, takes group ""), keyframes, takes/pick, `chain_flags` (re-anchor after `MAX_CHAIN`), `join_plan`, `MAX_REFS` budget, ANATOMY/REAL_SKIN + scene `link` lines, film `follow_samples` (scene k = `samples.follow_segments` shot k as [视频1], timing) and `auto_render`, `produce_episode` (assemble + srt + finish_video, recipe cache incl. `EDIT_VERSION`), `join_full`; long quick videos (`long_parts`/`plan_beats`/`long_specs`, owned by the other session's contract)
- `identity.py` film identity bible: `film["identity"]` = characters {name, look, cid|portrait} + locations
  {name, look, aliases, image}; `merge`, `analyze` (Muse reads script, tags scenes), `draw` (Muse images),
  `scene_people`/`scene_location` matching used by `films.shot_prompt`; Studio `_resync` after drawing
- Long films: `films.plan_length(minutes, episode_minutes)`, `scene_counts` (exact totals), split modes
  auto|ep1|ep2|ep3|ep5|custom (auto = Muse `plan` via `writer.normalize_plan`); writer chunks outlines (12 eps)
  and scenes (12), tops up short answers, `write_script(resume=True)`; `_chat` retries transient errors
  (`errors.is_transient`, `RETRY_DELAYS`, patch `writer._sleep` in tests); `errors.vi_reason` = Vietnamese text
- `ads.py` ad mode: `clean_brief`, `write_ads` (one episode per hook variant, scene `beat`/`product`),
  `product_lines` (product photo lock); film kind "ad", post `cta_card` -> `media.finish_video(cta=...)`
- `qc.py` clip QC + `likeness.py` face score (`Studio._verify` = `qc.check` then `likeness.check_clip`): black/frozen/too-short
  or face median < `REJECT_BELOW` (once per job, `<job>.face.json`) -> ValueError -> re-render; scores come from the
  `faceqc` container (backend/faceqc, OpenCV YuNet+SFace on CPU, 127.0.0.1:18630); skipped when it is down.
  Non-film batches name their expected people in `<batch>/cast.json` (`likeness.save_cast`); `/crop` makes the
  face crops (`likeness.crop_faces`, Studio chore `crop-<cid>` on add/photos/startup). A rejected render waits
  as `<job>.best`; if the re-render scores lower it is swapped back (`restored`). `clip_score` -> job `face` in
  `Studio.batch` (badge in the UI), `/api/batches/<b>/redo {job}` = `Studio.redo_job` (non-film, `reset_clip`)
- Nhạc & Giọng (web/music.js|css, view `#nhac`): `audio.py` (ffmpeg+stdlib: onset flux, Ellis DP beats,
  downbeats from bass, bar energy = loudness + busyness, `find_sections`, speech `silences`/`speech_pieces`, `cut`);
  `synth.py` stdlib synth (STYLES, cached notes, stems -> ffmpeg master, two-pass linear loudnorm keeps the build);
  `music.py` library output/nhac/<id>/track.json (`plan_score` writer JSON -> `normalize_score`/`fit_bars`,
  `fallback_score`, `score_grid` exact grid, `compose` chore `music-<id>`, uploads analysed by `musicqc-<id>`);
  `beatvideo.py` projects output/<mv|gn>-<id>/project.json: mv = `cut_plan` (shots on bar lines, short in big
  sections) + `write_shots` + `mv_specs` (song slice [音频1]); gn = voice pieces -> `voice_specs` (lip sync,
  chained); `Studio._produce_beat` -> `beatvideo.assemble` (exact frames per span, original sound underneath)
- `publish.py` per-episode cover + caption ("Gói đăng")
- `campaign.py` "Quảng cáo" view (web/campaign.js|css): brief (purpose, output image|video, refs tagged NV/SP/BC
  from tray uploads or library characters) -> `plan` (writer sees ref thumbs via `chat(images=)`, `fallback_plan`)
  -> `shot_prompt` (tags -> [图N] in role order + likeness locks) -> `render_image` (Studio pool, one per slot)
  or `video_specs` (batch `qc-<id>`); stored in output/quang-cao/<id>/campaign.json
- `heal.py` self-healing: Muse refusals -> `soften` (writer rewrite keeping tokens, rule fallback), runner retries
  softer; `Studio._revive` re-queues revivable failed clips (`REVIVE_ROUNDS`) before assembling
- Speed: `Studio.capacity()` (slots = healthy accounts x `Settings.jobs_per_account`), `_lane`/`_hold` give chat/image
  chores the account; `backend/boot_multi.py` (compose entrypoint) swaps muse2api's ACCOUNT_POOL for `MultiJobPool`
  (`MUSE2API_JOBS_PER_ACCOUNT` jobs per account; warm-up/account tests stay exclusive);
  compose patches muse2api first-token 40 s -> `MUSE2API_FIRST_TOKEN_SECONDS`
- `films.same_place`: chain only inside one location; `GRADES` = one colour grade per film; writer has
  LENSES + camera_note + light fields and DoP rules
- `Studio.recover()` on startup: un-stick writing/working states, resume unfinished batches unless in paused.json
- `media.py`: `assemble` keeps source fps (24, no judder), trims frozen/eased head/tail (`clip_stats`, `freeze_bounds`, `ease_bounds`, `trim_bounds`), `color_offsets` per location, transition "auto" via `joins`/`groups` (`JOIN_SECONDS` 0.25/0.6/1.0 s, trims capped by `MIN_KEEP`/`MAX_TRIM_SHARE`), xfade+acrossfade (chunked), returns timeline; `finish_video` = subs/title/music ducking/1080p/fades, ads hold the last frame `CTA_HOLD` s; `concat_files` stream-copies episodes into the full film
- `samples.py` sample library (output/mau/<folder>/<sample>/): streamed upload, `analyse` (ffmpeg scene cuts,
  `plan_segments` <=10 s snapped to cuts, thumb + contact sheet), `style_text`/`style_segments` for films,
  `remake_specs` (segment = `[视频1]`, faces `[图N]`, batch `tt-<sample>-<n>`, group `ban-moi`)
- Tests: `factory/tests/` (+ `test_studio.py`) with `fake_server.py` (prompt keywords REFUSE/FLAKY/QUOTA/LOST script failures)

## Rules
- Film batches never use `join_groups`; `Studio._produce` -> `films.produce_film`.
- Store.sync(keep_done=True) for films: edited finished scenes become "stale"; only `redo` re-renders.
- Python 3.11+, **stdlib only**, type hints, `from __future__ import annotations`.
- User-facing text in Vietnamese; code, identifiers, comments in English.
- Never charge an attempt for quota waits, server-down or lost tasks; never re-render a `done` job
  unless its `spec_hash` changed. Add a test in `test_runner.py` for any new state transition.
- New upstream error text → add pattern to `errors.py` + a case in `test_jobs.ClassifyTest`.
- Run tests before saying done: `PYTHONPATH="factory;factory/tests" python -m unittest discover -s factory/tests`

## Token budget
- Use CodeGraph (`codegraph_explore`) first; this repo is indexed. Don't Read whole upstream files
  (`backend/muse2api/app.py` is 3k lines, `engine.py` 2k) — grep the function you need.
- Never read `output/`, `backend/data/`, `*.mp4`, `factory.db`, `run.log` in full; use `mf status <batch>`
  or `tail` the log.
- Keep answers short; show diffs, not whole files.
