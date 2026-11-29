---
name: swim-workout-interview
description: Interactively collect drill specs (intensities and rep structure) for new swim workouts and write them into config/course_config.yaml. Use when the user says 'interview <date>' or 'interview <date1> <date2> ...' (e.g. 'interview april 22' or 'interview april 22 25 27'), when a date appears in data/swim_workouts.csv with no matching entry in config/course_config.yaml, or proactively at the end of any swim pipeline run that produced new dates.
---

# Swim Workout Interview

Run every command from `~/Software/Prototypes/swim`.

Capture the planned drill structure for a new swim workout and persist it into `config/course_config.yaml` so the dashboard pipeline can classify segments correctly.

Scope: **drills only** (the main set). Warmup defaults are skipped, cooldown defaults to `2×100m CD` (auto-classified for benchmark swims, conventional for all others).

For **known slots** and pasted drill lists (no "undefined date" detection), use swim `AGENTS.md`, section "Drill entry (`/entrydrill`)", and the shared ``swim.config.course`` helpers (``drill``, ``format_drill_list_yaml``, ``parse_slot_name``).

## When to Run

Trigger automatically after `python -m swim`, `python -m swim dashboard`, or any work touching `data/swim_workouts.csv`. Also trigger on explicit short-form prompts:

| User says | Means |
|---|---|
| `interview april 22` | One workout: 2026-04-22 |
| `interview april 22 25 27` | Three workouts: Apr 22, Apr 25, Apr 27 (month inherits from the first token) |
| `interview apr 22, may 3` | Two workouts: 2026-04-22 and 2026-05-03 (month resets when a new month token appears) |
| `interview` (no args) | Run detection (Step 1) and interview anything found |

Year is implicit: use the year of `data/swim_workouts.csv`'s most recent date (currently 2026). If a date is more than 6 months in the future, ask the user to disambiguate.

## Workflow

```
- [ ] Step 1: Detect or parse dates
- [ ] Step 2: Compute the session (**W{n}S{m}** under `workouts`, with `date:` when off-schedule or pre-course)
- [ ] Step 3: Interview the user (one date at a time)
- [ ] Step 4: Write entry into config/course_config.yaml
- [ ] Step 5: Re-run pipeline and confirm
```

### Step 1: Detect or parse dates

If the user's prompt matches `interview <month> <day> [<day> ...] [<month> <day> ...]`, parse the dates directly — skip the detector. The first month token applies to all following bare day numbers until another month token appears.

**Auto-proposal first:** since the `swim` alias runs `python -m swim auto`, most new swim dates already get a proposed session in `course_config.yaml` (benchmark-paced main set, 0-4 x100 m warmup/cooldown with 25/50 m autoset merging). Run the pipeline output to see what was proposed. This interview flow is the **fallback** for dates `auto` could not classify:

- the runner printed `manual interview required` for the date, or
- the date is still listed as undefined:

```bash
python -m swim.config.course undefined
```

Shared code lives in ``swim.config.course.undefined_workouts``. Output is one undefined date per line: `YYYY-MM-DD\t<weekday>`. Empty output means nothing to do — exit silently. Already-classified dates and 1000 m benchmark swims are filtered out (they don't have drill specs).

### Step 2: Compute the slot

Slot assignment in `config/course_config.yaml` is **chronological by config key**, not by weekday:

- `n = ((date - start_date).days // 7) + 1` (week index; pre-course = `<= 0`)
- `m` = the next available `weeks.<n>.workouts.<m>` key for that week, in numeric order. The Mth chronological course swim of week N gets `WnSm`. The schedule has no notion of weekdays.

**Pre-course swims** (`n <= 0`) MUST be added with an explicit `date: "YYYY-MM-DD"` field — the chronological pool starts at `start_date`, so unpinned pre-course slots can never be paired.

**Off-schedule swims** (extra benchmark, recovery swim, anything outside the planned cadence) use the same `weeks.<n>.workouts.<m>` map: add the **next unused numeric key**, **always include `date:`**, and optional **`label:`** for dashboard display (e.g. `label: '1k'`). They are still labeled **`WnSm`** in tooling — existing session keys are not renumbered.

Conflict scan (sanity check that no two slot keys collide):

```bash
rg "^      [0-9]+:" config/course_config.yaml | sort | uniq -c | awk '$1 > 1'
```

If you suspect a date pin already exists for the new date, scan pins:

```bash
rg "date:" config/course_config.yaml -B 1
```

### Step 3: Interview

For each undefined date, use `AskQuestion` (one form per date) to collect:

1. **Confirm slot** — next scheduled **W{n}S{m}** for that week, or a **new** `workouts.<m>` row with **`date:`** for an off-schedule swim. Default: next **workouts** key under that week.
2. **Main set start index** — segment number where the main set begins (skip if `1`, the default). Look at the raw segments first using:
   ```bash
   rg "^<date>" data/swim_workouts.csv
   ```
   Show the segment list to the user so they can pick.
3. **Drill blocks** — repeat until the user signals "done":
   - `reps` (integer)
   - `dist` (50, 100, 150, 200, ...)
   - `intensity` (`60%`, `70%`, `80%`, `90%`, or a free-text `desc` like `2-stroke`, `pull buoy`)

Keep the interview tight: one `AskQuestion` per concept, not 10 separate questions. Group reps + dist + intensity into a single multi-part question per block.

### Step 4: Write to config/course_config.yaml

For a scheduled slot, insert under `weeks.<n>.workouts.<m>` **at the top of the parent mapping** (newest-first convention: new weeks above existing weeks). **Within a week, sessions stay in chronological order** (oldest first, top to bottom, ascending keys) — never insert a newer session above older ones. For an off-schedule swim, add another `weeks.<n>.workouts.<m>` with **`date:`** (and optional **`label:`**). For pre-course slots (`n <= 0`), `date:` is also required.

**YAML key order (required):** Under each workout dict, put **all non-drill keys before `drills:`** — `date`, optional `label`, optional `warmup`, `mainset_start`, `phantom_segments`, `distance_adjustment`, `cooldown`, then `drills`. `scripts/swim_anchors.py` enforces this on write via `swim.config.course.workout_yaml_order.reorder_workout_dict_place_drills_last`.

Scheduled template (omit empty fields):

```yaml
      <m>:
        # <one-line note about the workout>
        date: "<YYYY-MM-DD>"        # only for n <= 0 (pre-course)
        label: "<short label>"      # optional — dashboard display instead of W{n}S{m}
        mainset_start: <n>   # only if not 1
        drills:
          - { reps: <r>, dist: <d>, intensity: "<i>" }
          - { reps: <r>, dist: <d>, desc: "<text>" }
        # cooldown omitted — inherits the 2×100m CD default
```

Off-schedule swim (same `workouts` section; **`date:`** required):

```yaml
      <m>:
        date: "<YYYY-MM-DD>"
        label: "<optional display label>"
        drills:                 # optional — omit for unstructured benchmarks
          - { reps: <r>, dist: <d>, intensity: "<i>" }
```

**Never** add `cooldown:` unless the user explicitly says it differs from `2×100m CD`. The default is documented at the top of `config/course_config.yaml`.

When **editing** an existing workout, **never copy** a prior `cooldown:` / `cooldown: []` line by habit—**omit** `cooldown` for the normal default unless this interview turn explicitly chose otherwise (same rule as `/entrydrill`).

### Step 5: Re-run and confirm

```bash
python -m swim 2>&1 | tail -3
```

Then read the affected date back out of `data/dashboard_payload.json` and show the user where the segments landed across the three panels:

```bash
python -c "
import json
p = json.load(open('data/dashboard_payload.json'))
date = '<YYYY-MM-DD>'
for panel in p['panels']:
    pts = []
    for tr in panel['traces']:
        for pt in tr.get('rep_points', tr.get('points', [])):
            if pt.get('date') == date:
                pts.append((tr['name'], pt.get('distance_m'), pt.get('pace_per_100m_sec') or pt.get('value')))
    if pts:
        print(panel['panel_id'], pts)
"
```

If the user spots a misclassification, loop back to Step 2 with corrections.

## Conventions

- **Slot assignment**: chronological pairing uses keys under `weeks.<n>.workouts.<m>`. New entries are inserted at the top of their parent mapping (newest-first). There is no fixed weekday schedule — session ids are **`WnSm`**.
- **Off-schedule swims**: same `workouts` map with an explicit **`date:`** (and optional **`label:`**); use the next free integer key — do not renumber existing workouts.
- **Pre-course pinning**: every entry under `weeks."-1"`, `weeks."0"`, etc. needs an explicit `date:`.
- **Default cooldown**: `2×100m CD` — never write it explicitly.
- **Intensity values**: only `60%`, `70%`, `80%`, `90%`, `CD`, or free-text `desc` for drills (e.g. `2-stroke`, `pull buoy`, `kickboard`).
- **Pull buoy + intensity**: combine via `desc`, e.g. `{ reps: 2, dist: 100, intensity: "70%", desc: "pull buoy" }`.

## Anti-patterns

- ❌ Don't infer the slot from weekday — there is no weekday schedule. Use the chronological-config-key rule.
- ❌ Don't add an off-schedule swim by **replacing** or **renumbering** an existing `workouts.<m>` block — add a **new** key with **`date:`** so existing **`WnSm`** ids stay stable.
- ❌ Don't add a pre-course entry without `date:` — it can never be paired.
- ❌ Don't add CD entries by default — auto-classification handles them.
- ❌ Don't silently guess intensities for dates `auto` could not classify — ask the user. (For *routine* dates `python -m swim auto` proposes intensities from the pace benchmark table in `config/benchmark.yaml`; when it declines a date, the pace signal was too weak to trust.)
- ❌ Don't batch multiple dates into one form — one workout at a time, since each needs segment inspection.
