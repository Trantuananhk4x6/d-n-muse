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
- `kinds.py` character kind nguoi|con-vat|do-vat (`guess` from name/description, `of`): animals/objects get their own
  lock/angle/portrait prompts, no human ANATOMY/REAL_SKIN, skipped by likeness; char `kind`, identity entry `kind`
- `characters.py` faces -> 8 angles via Muse images (`make_angles(qc=)` redraws an angle until faceqc scores it
  as the same person, `ANGLE_TRIES`, angle `score`), `analyze_character` -> `faces.analyze` (faceqc /detect + /crop:
  subject = face recurring across photos or user pick, crops `mat-N`/`vai-N`, candidates, warnings; no human face ->
  untouched), `face_refs(size=)` crops first then angles scoring >= `faces.LOOSE`; voice lock (`set_voice`, `voice_from_clip`, `voice_ref`).
  `films.make_keyframes(score=)` redraws drifted keyframes (`likeness.image_people_score`, `KEYFRAME_TRIES`)
  `films.photo_keyframe` (scene action `keyframe-photo`, "Ảnh thật làm khung") opens a scene on the character's own
  best solo photo cut by `faces.frame_rect` (analysis rows keep `box`/`img`/`others`): Muse animates the real face,
  far closer than a drawn still (SFace ignores weight/age). `likeness._scan_size` shrinks images to 640 px before
  scoring and faceqc retries at `DETECT_SIDE`: YuNet misses faces > ~450 px. `characters.FACE_REFS` = 4 refs per person
- Face lock: `films.keyframe_todo` (people + new shot + not done) -> `Studio._face_lock` draws those keyframes
  (2 parallel) before `render_film`/`redo_stale`/scene redo render (`FACE_LOCK` status, `film.face_lock=False` off);
  `shot_prompt` puts the cast block first, `outfit_only` (photos carry the face), KHÔNG TRỘN MẶT for 2+ people
- Character lock for every view (`characters`): `find_cast` (names / @names in a prompt), `cast_people` (shared ref
  budget, kind per person), `lock_block`/`lock_line` (KHOÁ NHÂN VẬT + [图N] offset; animals/objects -> `kinds.lock_line`;
  `lock_mode(prompt, body lock_mode)`: "mat" = face swap only, "nguoi" = whole person). Used by `long_specs(people=)`
  (faces on EVERY part), Tạo video (`Studio._cast`, body `cast`, picked in the "Thêm nhân vật" dialog + names typed),
  Hàng loạt (`build_specs(lock=)`, chips `castPicker`), Kho mẫu remake, Nhạc & Giọng. `voice_lock` adds [音频N] +
  KHOÁ GIỌNG in quick/batch only when the prompt has speech
- `writer.py` screenwriter: `write_script` (bible then one Muse chat per episode, RULES), `import_script` (keeps dialogue), `rewrite_episode`, `clean_scene` (stable scene ids `s`+6hex, `link` = how a shot joins the previous; LINKS), causal story + complete-beat rules
- `films.py` production: `shot_prompt` modules + tokens ([图1] keyframe/prev frame, faces, [音频1] voice, [视频1] style), `scene_specs` (job `tNN-<sceneId>`, takes group ""), keyframes, takes/pick, `chain_flags` (re-anchor after `MAX_CHAIN`), `join_plan`, `MAX_REFS` budget, ANATOMY/REAL_SKIN + scene `link` lines, film `follow_samples` (scene k = `samples.follow_segments` shot k as [视频1], timing) and `auto_render`, `produce_episode` (assemble + srt + finish_video, recipe cache incl. `EDIT_VERSION`), `join_full`; long quick videos (`long_parts`/`plan_beats`/`long_specs`, owned by the other session's contract)
- `novel.py` Chuyển thể tiểu thuyết (film form mode "novel", body `novel_text|novel_file` + `rights` required,
  `minutes_per_chapter`; `POST /api/novel/preview`): `read_book` (.txt .md .docx .pdf .epub spine order),
  `split_chapters` (Chương/Hồi/Chapter/Quyển… headings, else ~12k parts), `group_chapters` (<= 60 episodes),
  `scene_plan` (scenes by chapter length); `write_novel` resumable: `digest` per group (summary, beats, verbatim
  quotes, people + aliases, places) -> one `BIBLE_PROMPT` bible for the whole book (identity.merge) -> each group
  through `writer._write_episode` with a faithful-adaptation `outline`; book text in films/<fid>/tieu-thuyet.txt
- `scoring.py` take scoreboard: `take_report(clip)` 0-100 = face 60 (from .face.json median, MATCH full) +
  picture 40 (.qc.json noise/flicker/cuts), Vietnamese notes; `films.chosen_clip` = editor's pick else `best_of`
  the finished takes (ties keep the base); Studio film view `scene_state[job].score` + `auto_pick`
- Muse-only finishing (no GPU here: Intel Iris Xe): `media.LOOKS` film grades (post `look` dien-anh|lanh|tu-nhien|off,
  default dien-anh = filmic curve + warm temp + grain/vignette/gradfun) and `media.SHARPEN` two-scale unsharp after
  the lanczos 1080p (tested on real clips: CAS and temporal denoise looked softer); film `takes_per_scene` 1-3 ->
  `films.ensure_takes` before `render_film` (best-of-N like seed sweeps, `scoring` keeps the winner)
- Hàng đợi (web/queue.js|css, view `#hang-doi`, nav badge from overview): `Studio.queue()` = running renders
  (elapsed vs `Store.render_seconds` median), waiting per batch, ETA over `capacity()`, live chores (`CHORE_LABELS`)
- `identity.py` film identity bible: `film["identity"]` = characters {name, look, cid|portrait} + locations
  {name, look, aliases, image}; `merge`, `analyze` (Muse reads script, tags scenes), `draw` (Muse images),
  `scene_people`/`scene_location` matching used by `films.shot_prompt`; Studio `_resync` after drawing
- Long films: `films.plan_length(minutes, episode_minutes)`, `scene_counts` (exact totals), split modes
  auto|ep1|ep2|ep3|ep5|custom (auto = Muse `plan` via `writer.normalize_plan`); writer chunks outlines (12 eps)
  and scenes (12), tops up short answers, `write_script(resume=True)`; `_chat` retries transient errors
  (`errors.is_transient`, `RETRY_DELAYS`, patch `writer._sleep` in tests); `errors.vi_reason` = Vietnamese text
- Voice/speaker: `films.voice_text` = one fixed voice per character (cast `voice_desc` > identity `voice` from
  the bible/analysis > `VOICE_BANK` by gender words + name hash); dialogue line names the only speaker, others silent;
  scenes without dialogue get "KHÔNG THOẠI"; writer rule: one speaker per shot
- Voice lock: `films.voice_pilots` = per speaker without a voice, the pilot job (first unchained line, alone if
  possible); their other lines get `after=pilot` (`JobSpec.spec_hash` ignores `after` without `chain`).
  `Studio._lock_voices` (verify hook + render/redo-stale) -> `films.capture_voice` -> film["voices"],
  films/<fid>/giong/; re-syncs so waiting lines carry [音频1] (`speaker_voice`: own voice > film voice).
  Listeners get an over-the-shoulder line (mouth hidden); speaker position from the shot (bên trái/phải)
- `campaign.py` (Quảng cáo): `FRAMES`/`PURPOSE_FRAMES` give every shot a fixed framing (no-people framings drop NV
  refs); headlines are printed by ffmpeg (`add_title`, raw kept, `retitle` on save), never drawn by Muse;
  `render_image` sends an Idempotency-Key and waits out 429/transient errors on the same task
- Veo/Seedance-style tools: `camera.py` PRESETS (Tạo video `#camera` select -> `Studio.quick` appends a
  "MÁY QUAY:" line); scene `sound` (writer field, foley + ambience, voice cues stripped) -> `films.sound_line`
  "ÂM THANH:" line (no music: post ducks it); "Nhiều cảnh" (`#multi`, body `multi`, > 10 s) ->
  `Studio._quick_film` makes a one-episode auto-render film (`SHOT_SECONDS` per shot); films default 1080p.
  ffmpeg denoise/CAS tested on real clips: it smooths skin, so only lanczos 1080p + light unsharp is used
- `voicematch.py`: Muse ignores [音频1] (99 Hz voice came back 123-162 Hz); `films.produce_episode` pitch-shifts
  each line to its speaker's reference (`films._voice_target` = `speaker_voice`, pilot clip skipped) with
  rubberband formant=preserved when > `TOLERANCE` off; pitch cached in `<clip>.pitch`, output `clips/giong/`.
  Muse's text "hết lượt tạo video trong 24 giờ" = WAIT_QUOTA (daily limit), never a refusal to soften
- `ads.py` ad mode: `clean_brief`, `write_ads` (one episode per hook variant, scene `beat`/`product`),
  `product_lines` (product photo lock); film kind "ad", post `cta_card` -> `media.finish_video(cta=...)`
- `qc.py` clip QC + `likeness.py` face score (`Studio._verify` = `qc.check` then `likeness.check_clip`): black/frozen/too-short
  /noise (`NOISE_LIMIT`)/flicker/>1 inner cut, or face median < `REJECT_BELOW` or mid-clip swap (`drift`/`tail`)
  (once per job, `<job>.face.json`, `weak` flag) -> ValueError -> re-render; `Runner(chain_ok=)` never chains
  from a `likeness.weak_clip` (next scene re-anchors on photos); cached last frames refresh when the clip is newer; scores come from the
  `faceqc` container (backend/faceqc, OpenCV YuNet+SFace on CPU, 127.0.0.1:18630); skipped when it is down
  Non-film batches name their expected people in `<batch>/cast.json` (`likeness.save_cast`/`batch_people`). A rejected
  render waits as `<job>.best`; if the re-render scores lower it is swapped back (`restored`). `clip_score` -> job
  `face` in `Studio.batch` (badge in the UI), `/api/batches/<b>/redo {job}` = `Studio.redo_job` (non-film, `reset_clip`).
  faceqc `/crop` with `rects` cuts boxes (faces.analyze), without = square portrait of the largest face
- Nhạc & Giọng (web/music.js|css, view `#nhac`): `audio.py` (ffmpeg+stdlib: onset flux, Ellis DP beats,
  downbeats from bass, bar energy = loudness + busyness, `find_sections`, speech `silences`/`speech_pieces`, `cut`);
  `synth.py` stdlib synth (STYLES, cached notes, stems -> ffmpeg master, two-pass linear loudnorm keeps the build);
  `instruments.py` real CC0 recordings (VCSL + VSCO 2 CE: piano, violin/cello sections, pizz, harp, glock,
  đàn tranh, snare/hat/clap/shaker/tom/cymbals/timpani) downloaded once to output/nhac-cu (`install`, Studio
  POST /api/music/instruments); `synth.note`/`drum` play them when `instruments.ready()` (cache key includes it),
  else synth voices (`STAND_IN`); `OCTAVE_FIX` = measured octave of VSCO strings/tranh/glock names; `HIT_SECONDS`
  trims room tails; flute + horn too (`missing()` = kinds added after a download). Styles `dangian` (đàn tranh +
  flute lead) and `piano`; cinematic adds harp `arp`, timpani, `horns`. Arrangement: `phrase_melody` (4-bar
  phrases, chord tones on strong beats, ends home, one line per section kind, `verse_lead`), `lead_voicing`
  (smallest chord moves), drum accents/ghosts/fills; master = per-stem high-pass + sends into one `reverb_ir`
  hall (afir irnorm=-1, unit-energy IR, `REVERB_WET`) + post-loudnorm limiter (true peak < -2 dB);
  `music.py` library output/nhac/<id>/track.json (`plan_score` writer JSON -> `normalize_score`/`fit_bars`,
  `fallback_score`, `score_grid` exact grid, `compose` chore `music-<id>`, uploads analysed by `musicqc-<id>`);
  `beatvideo.py` projects output/<mv|gn>-<id>/project.json: mv = `cut_plan` (shots on bar lines, short in big
  sections) + `write_shots` + `mv_specs` (song slice [音频1]); gn = voice pieces -> `voice_specs` (lip sync,
  chained); `Studio._produce_beat` -> `beatvideo.assemble` (exact frames per span, original sound underneath)
- Singer (Muse has no singing API; it only sings inside a video clip): track `sing`/`voice` -> `lyrics.py`
  (`write` writer lyrics per sung section, `from_text` user paragraphs by role: chorus = repeated/2nd paragraph,
  `ensure_verse`, `melody` = one note per syllable, Vietnamese tones steer the contour, chord tones on strong
  beats, identical lines = identical tune, `cues` karaoke subtitles). Instrumental drops the lead hook
  (`score["vocal"]`), guide = + `synth.melody_stem` (giai-dieu.m4a). Booth (tab Phòng thu, Web Audio capture,
  latency offset) or upload -> POST /api/music/<id>/vocal (raw) -> `music.save_take` + `sing` chore `vocal-<id>`:
  `vocal.prepare` (align, denoise) -> `vocal.tune` (`tune_plan` NSDF pitch per note -> written note when within
  `NEAR` cents else nearest key note; `render_tuned` rubberband formant=preserved segments + crossfades) ->
  `vocal.mix_song` (vocal chain + plate, instrumental ducked, -14 LUFS) = bai-hat.m4a. MV `singer`: "voice"
  (dry vocal slice [音频1], lip sync, finished mix underneath) | "muse" (guide slice [音频1], Muse sings the
  words; `beatvideo.muse_vocal` pulls each sung clip's voice, `snap_plan` to the key, mixes over the instrumental);
  `lyric_subs` burns `lyrics.cues`. web/music.js = tabs (Sáng tác, Thư viện, Phòng thu, MV, Giọng nói, Đã làm)
- Beat-video face lock (project `face_lock`, default on, like films' khoá mặt): `beatvideo.mv_face_targets` (shots
  naming the cast + the singer while singing) / `voice_anchors` (first piece, then every `MAX_CHAIN`+1; unchained
  pieces all) -> `Studio._beat_faces` chore `keyframes-<batch>` (Muse lane) -> `draw_keyframe` (face photos,
  redrawn < `KEY_MATCH` via `likeness.refs_score`) -> output/<batch>/khung/NNN.webp = [图1] + `FRAME_LINE`, faces
  offset 1; then `_mv_jobs` / `_voice_jobs` queue the clips. A failed still = shot renders from photos as before
  Anchor still (`pick_anchor`: most people) is drawn first; every other still gets it as a ref + `anchor_line`
  (same hair/outfit, not its background). Booth takes: `vocal.auto_offset` (10 ms energy-onset peaks vs note starts,
  real frame = 110 samples) shifts the take once (`aligned`, `auto_shift`); a later manual nudge is kept.
  AI-singer pieces are loudnormed to -18 LUFS with soft ends (`clip_voice`)
- `publish.py` per-episode cover + caption ("Gói đăng")
- `stills.py` Phim từ ảnh (idea from iMuse 1.4): film post `stills` -> `films.produce_episode` uses
  `films.scene_still` (keyframe moved by `motion_for` scene camera, zoompan on a 3x picture, silent) for scenes
  with no finished clip, joins touching a still = "scene" dissolve; cached in clips/anh/. Turning it on
  (`Studio._stills_film`) draws keyframes for scenes lacking clip + picture, then produces
- `campaign.py` "Quảng cáo" view (web/campaign.js|css): brief (purpose, output image|video, refs tagged NV/SP/BC
  from tray uploads or library characters) -> `plan` (writer sees ref thumbs via `chat(images=)`, `fallback_plan`)
  -> `shot_prompt` (tags -> [图N] in role order + likeness locks) -> `render_image` (Studio pool, one per slot)
  or `video_specs` (batch `qc-<id>`); stored in output/quang-cao/<id>/campaign.json
- `remix.py` Tạo video > "Dựng từ video có sẵn" (web/remix.js|css, `#tao-mode` switch): source video stays the
  backbone and keeps its sound; items = cover (picture replaced, original audio continues) | insert, kind ai
  (Muse clip, batch `dl-<id>`) | asset (user's tray picture/clip, tags TL1..). `analyse` (preview, frames, cuts,
  `detect_pauses`), `plan` (writer sees frames) / `fallback_plan`, `clean_items` (frame grid, no overlaps),
  `timeline` + `assemble` (pieces H.264+PCM .mov cached by content, concat, loudnorm); Studio `_remix_assemble`
  runs from `_work`; stored in output/dung-lai/<id>/project.json
- `heal.py` self-healing: Muse refusals -> `soften` (writer rewrite keeping tokens, rule fallback), runner retries
  softer; `Studio._revive` re-queues revivable failed clips (`REVIVE_ROUNDS`) before assembling. A text-only reply
  that is not a "no" (`heal.text_only`, `_DECLINE`) is first resent as written + `heal.INSIST` (runner `insisted`),
  softening starts after that. `runner.duplicate_of`: a download byte-identical to another job's clip = re-render
- Speed: `Studio.capacity()` (slots = healthy accounts x `Settings.jobs_per_account`), `_lane`/`_hold` give chat/image
  chores the account; `backend/boot_multi.py` (compose entrypoint) swaps muse2api's ACCOUNT_POOL for `MultiJobPool`
  (`MUSE2API_JOBS_PER_ACCOUNT` jobs per account; warm-up/account tests stay exclusive);
  accounts Meta refuses video for ("không khả dụng cho tài khoản này ở khu vực") are learned into
  data/no_video_accounts.json and skipped for video leases only (still draw pictures / chat);
  compose patches muse2api first-token 40 s -> `MUSE2API_FIRST_TOKEN_SECONDS`
- `films.same_place`: chain only inside one location; `GRADES` = one colour grade per film; writer has
  LENSES + camera_note + light fields and DoP rules
- `Studio.recover()` on startup: un-stick writing/working states, resume unfinished batches unless in paused.json
- `media.py`: `assemble` keeps source fps (24, no judder), trims frozen/eased head/tail (`clip_stats`, `freeze_bounds`, `ease_bounds`, `trim_bounds`), `color_offsets` per location, transition "auto" via `joins`/`groups` (`JOIN_SECONDS` 0.25/0.6/1.0 s, trims capped by `MIN_KEEP`/`MAX_TRIM_SHARE`), xfade+acrossfade (chunked), returns timeline; `finish_video` = subs/title/music ducking/1080p/fades, ads hold the last frame `CTA_HOLD` s; `concat_files` stream-copies episodes into the full film
- `samples.py` sample library (output/mau/<folder>/<sample>/): streamed upload, `analyse` (ffmpeg scene cuts,
  `plan_segments` <=10 s snapped to cuts, thumb + contact sheet), `style_text`/`style_segments` for films,
  `remake_specs` (segment = `[视频1]`, faces `[图N]`, batch `tt-<sample>-<n>`, group `ban-moi`)
- Tests: `factory/tests/` (+ `test_studio.py`) with `fake_server.py` (prompt keywords REFUSE/FLAKY/QUOTA/LOST script failures)

- Joins between 10 s clips: `films.chain_flags` chains only same place AND same shot-size family (`same_framing`,
  `FRAMING`); a new angle is a straight cut. `media.last_frame` = hand-over frame before the eased/frozen tail
  (`handover_tail`), and `assemble` cuts the clip at that same frame for "seamless" joins, drops `PICKUP_FRAMES`
  of the next clip; `JOIN_SECONDS` seamless 0.083 / cut = one frame (hard cut; any xfade under one frame truncates the video) / scene 1.0; `runner.join_groups` passes chained
  joins to `join_clips(joins=)`; `films.episode_title` strips a doubled "Tập N:"

- `brain.py` studio memory in output/nao/: `Runner(brain=)` notes every outcome (su-kien.jsonl, `category`),
  `done(healed)` keeps the rewrite Muse accepted (sua.json) and `Runner._prompt` sends it first next time;
  `hints()` (refused phrases need `MIN_REFUSED` distinct scenes, owner rules ghi-chu.md) goes into `writer._chat`
  SYSTEM; BAI-HOC.md digest (time lost per cause); `backfill` learns muse2api data/tasks.json once.
  `muse_skill`/`teach_prompt` + `Studio.teach_muse` write `workspace/custom-skills/xuong-phim/SKILL.md` on every
  account's Muse VM via boot_multi route `POST /x/accounts/{aid}/chat` (`MuseClient.chat_on`)
- `adstory.py` long video ads in "Quảng cáo" (output video): brief `length` in `LENGTHS` 10 s-3 min ->
  `shots_for` clips, `beats` (hook first, cta last, `BEATS` -> framing), `product`/`product_kind` (`PRODUCT_KINDS`
  physical vs service/app/course, `guess_kind`), `plan_lines` (continuity, hook_text, cta_text, one `line` +
  `speaker` per clip, product name said aloud); `campaign.shot_prompt` adds `prompt_lines` (RIGID product,
  `CLIP_RULES`), keeps product + place refs in every clip, product hero first for `PRODUCT_FIRST` beats;
  `Studio._campaign_assemble` (batch `qc-`) -> `adstory.assemble` = hard cuts + burned subs + hook title + CTA card
  -> quang-cao.mp4; faces checked via `likeness.save_cast` for library characters
- `login.py` "Đăng nhập tài khoản Muse": one clean Chrome/Edge window per pasted email (`parse_emails` drops
  password-like cells), stdlib CDP `Storage.getCookies` (httpOnly) + `/api/session` "assigned" check ->
  `Studio._login_saver` (`import_cookies`, or `update_cookies` for a known label); web/brain.js
- boot_multi.py also re-sets `__Host-` cookies by URL (Chromium drops them with a domain). Measured 2026-12:
  64% of account time went to failed renders (15-min "no result" timeouts) -> MUSE2API_VIDEO_TIMEOUT 720
  (slowest real success 554 s)

## Rules
- Film batches never use `join_groups`; `Studio._produce` -> `films.produce_film`.
- Store.sync(keep_done=True) for films: edited finished scenes become "stale"; only `redo` re-renders.
- Python 3.11+, **stdlib only**, type hints, `from __future__ import annotations`.
- User-facing text in Vietnamese; code, identifiers, comments in English.
- Never charge an attempt for quota waits, server-down, lost tasks, a busy server (`errors.is_busy`) or a task
  still "queued" on muse2api (the runner waits, `QUEUE_LIMIT`; job_timeout counts only after `queue_elapsed`); never re-render a `done` job
  unless its `spec_hash` changed. Add a test in `test_runner.py` for any new state transition.
- New upstream error text → add pattern to `errors.py` + a case in `test_jobs.ClassifyTest`.
- UI changes: follow the `studio-check` skill (sandboxed Studio preview, never the real muse2api port).
- Run tests before saying done: `PYTHONPATH="factory;factory/tests" python -m unittest discover -s factory/tests`

## Token budget
- Use CodeGraph (`codegraph_explore` MCP tool, or `codegraph explore "<query>"` in the shell) first; this repo is
  indexed (`.codegraph/`, auto-syncs; run `codegraph init --yes` once in a new worktree). Don't Read whole upstream files
  (`backend/muse2api/app.py` is 3k lines, `engine.py` 2k) — grep the function you need.
- Never read `output/`, `backend/data/`, `*.mp4`, `factory.db`, `run.log` in full; use `mf status <batch>`
  or `tail` the log.
- Keep answers short; show diffs, not whole files.
