# Tasks without a planned day: proposal

Open questions are numbered at the end. Each one carries the default I would
build with, marked `[assumed: …]`. Answer inline, as before.

## What you asked for

- A task no longer needs a date.
- Every task view has a clearly defined behaviour for a task without one.

**Which date.** The due date is already optional (`due_on`, nullable). What is
mandatory is the **planned day**, `planned_on`: `NOT NULL` in the schema,
required in `SyncTodoPayload`, defaulted to today in `newTaskFields`, and
reverted by the modal when the box is emptied. This proposal makes that one
optional. `[assumed: Q1]`

## The approach

There is one sensible way: `planned_on` becomes nullable, and null means *no
planned day*. I rejected the alternatives:

- **A sentinel date** (say `9999-12-31`) invents data. Every label, sort and
  comparison would also need to know about it.
- **A separate "someday" flag** stores one fact twice. A flag and a date could
  then disagree.

Two rules follow from it:

- **A time needs a day.** `planned_at` without `planned_on` means nothing, so
  it is refused. The modal clears both together, and the quick-add turns
  `at 9` into today at nine.
- **A new task has no day unless something gave it one**: a typed date, a
  column that stands for a day, or the calendar. `[assumed: Q2]`

## Every view

| View | A task with no planned day |
| --- | --- |
| **Task card** | No planned chip. The empty space is the "none" state, as it already is for a missing due date. Time, due and other chips are unchanged. |
| **Task modal** | *Planned* loses `required` and gains the × clear button that *Due* has. Its `dayLabel` line shows only when a day is set. *At* stays in place but is disabled while there is no day. Clearing the day clears the time in the same write. `[assumed: Q4]` |
| **Quick-add** | `newTaskFields` no longer defaults the day to today. A day comes from the column preset or the typed text, as before. A typed time with no day takes today. The preset line says nothing about the date when there is none. |
| **Plain** (default) | Layout unchanged. A task added here has no day. |
| **Date** | A fifth column, **No date**, after *Later*. Dropping a task in clears the day and the time. Dragging one out takes that column's day (*Past* gives yesterday, *Later* gives the day after tomorrow, as now). Its quick-add sets nothing, and *Past*'s sweep still goes to *Later*. Today a null day falls into *Later* by accident (`null < today` is false). `[assumed: Q3]` |
| **Kanban** | An undated task goes to **Backlog**, whose hint becomes *Another day or none*. Drops follow the nearest-value rule: Planned → Backlog still writes tomorrow, Active leaves an undated task undated, Planned writes today. Quick-add presets: *Planned* gives today; *Backlog*, *Active* and *Done* set no day, because no day is now the nearest legal value from "no opinion". `[assumed: Q5]` |
| **Eisenhower, Size, Lists** | No change. None of these columns reads the planned day. Tasks added here used to get today only through the default, so they now have no day. |
| **Archive** | No change beyond the missing chip. It is ordered by `archived_at`. |
| **Calendar: Week and Day** | Not drawn, since there is no day to draw it on. Day counts are unaffected. With *Due* on, an undated task that has a due date gets its hollow mark with no connector, the same as a task planned off-screen (`truncated`). Today `dueMarks` skips such a task entirely. `[assumed: Q6]` |
| **Calendar: phone agenda** | Not listed under any day. A due date lists it in that day's due rows, which come from the same `dueMarks`. |
| **Landing card** | A fifth reading after the existing four (overdue, due today, planned today, in the past): **N with no date**. *Nothing planned* is shown only when no open task is left at all. `[assumed: Q7]` |
| **Focus: typed task** | Still planned today. It is the day the work happened, not a guess. `[assumed: Q8]` |
| **Start focus from a task** | No change. |

The Date view's pager has a risk. Below 48rem the columns become equal tabs,
and five tabs at 320px give about 59px each. *Tomorrow* may not fit with the
house's 15% headroom. I will measure that first. If it fails, the label is the
question, not the layout (see Q3).

## Data and API

- **Migration** `todos_planned_on_optional`:
  - A batch rebuild of `todos` that makes `planned_on` nullable and adds
    `ck_todo_time_needs_day`: `planned_at IS NULL OR planned_on IS NOT NULL`.
    The nullability change rebuilds the table anyway, so the constraint costs
    nothing extra.
  - The rebuild runs with foreign keys off (`env.py`), so steps and
    `pomodoros.todo_id` survive. `ix_todos_user_planned` stays.
  - **Downgrade** raises with a count if any row has no day. It never fills a
    day in.
  - Rehearsed on a copy of production before deploying, as always.
- **`models.py`**: `planned_on: Mapped[date | None]`. The docstrings that say
  "mandatory" are updated (the section comment, `planned_on`, `due_on`'s
  "optional where `planned_on` is not", `Todo`'s class line).
- **`schemas.py`**:
  - `TodoOut.planned_on: date | None`.
  - `SyncTodoPayload.planned_on: date | None = None`.
- **`apply_todo`** refuses a time without a day as a conflict for that intent
  alone: *A planned time needs a planned day*. It is a rule, not a payload the
  server cannot parse, so it does not go through `_malformed`. The intents
  behind it still apply.
- **No new endpoint.** `todo.upsert` accepts null, and reads return null.
  `todoPayload` already sends `planned_on` as a field, so an undated row
  round-trips.
- **Types**: run `pnpm api:generate`. `planned_on` becomes `string | null`, and
  the type check then flags every place that reads it as a string. That list
  is the audit.
- **Old open tabs**: the server and client ship as one image. A tab still
  running the old build shows an undated task under *Later*, and its modal
  shows an empty required box. Reloading fixes both. I'd do nothing about this.

## What I'd remove

- The today default in `newTaskFields`, with its long comment.
- The modal's revert-on-empty branch.
- `TaskCard`'s comment saying a task with no day "cannot be stored". The guard
  becomes the real rule.
- `TodoDraft`'s required `planned_on`.

## Tests I intend to write first

Backend (`test_todos.py`, `test_sync.py`, `test_migrations.py`):

- An upsert without `planned_on` stores null and reads back null.
- An upsert sending null clears the day of an existing task.
- A time without a day is refused for that intent, and the next intent in the
  queue still applies.
- The migration:
  - rebuilds `todos` (`rootpage` moves, with downgrade as the positive
    control);
  - keeps rows, steps and a pomodoro's `todo_id`;
  - adds the constraint;
  - on downgrade with an undated row, raises and changes nothing.

Unit (vitest):

- `date.columns` puts an undated task in *No date*, not *Later*.
- Dropping into *No date* clears both fields. Dropping from it sets each
  column's day. Dropping within it is `{}`. Its preset is `{}`.
- `board`:
  - an undated task is in Backlog;
  - Backlog, Active and Done presets carry no `planned_on`;
  - Active keeps an undated task undated.
- `newTaskFields`:
  - no default day;
  - a time alone becomes today;
  - `presetSummary` names no day when there is none.
- `placeBlocks` ignores undated tasks. `dueMarks` gives an undated, due task a
  truncated mark with no connector. `agendaDay` lists it under due.

End to end:

- A quick-add in Plain stores `planned_on: null`, and the card has no planned
  chip.
- Date view:
  - five columns, every one counted;
  - drag Today → No date clears the day and the time;
  - drag No date → Tomorrow sets it.
- Modal:
  - the clear button empties the day and the time in one write;
  - *At* is disabled with no day;
  - there is no reads line.
- Kanban: an undated task is in Backlog, and Backlog's quick-add stores null.
- Calendar:
  - an undated task is not drawn;
  - with *Due* on, its mark is drawn and truncated.
- Landing: with only undated open tasks, the card reads *N with no date*.
- At 320px, the Date pager's five tabs fit with 15% headroom, measured.
- An undated task created offline syncs once the device is back online.

Each load-bearing behaviour gets a mutation probe that a named test fails:

- restoring the today default;
- removing the constraint and the `apply_todo` check, one at a time;
- dropping the *No date* bucket;
- restoring `dueMarks`' `!task.planned_on` skip.

## CLAUDE.md, once built

- **Todos › Dates**: `planned_on` becomes "optional; null is *no planned day*;
  a time needs a day". Remove the sentence about the default.
- **Groupings**: the Date view's *No date* column, and the landing card's
  fifth reading.
- **Settled decisions**: *A planned date* changes from *Mandatory* to
  *Optional. A time needs one; a new task has none unless a column, the text,
  the calendar or Focus gives it*.

## Open questions

1. **The planned day, not the due date.** You wrote "due date", but that one
   is already optional. `[assumed: you mean the planned day]`
2. **Default for a new task**: no day, wherever nothing gives one (Plain,
   Eisenhower, Size, Lists, Kanban apart from Planned). `[assumed]` The
   alternative is to keep today as the default and only allow clearing it in
   the modal. That changes less, but most tasks would still get a date nobody
   chose.
3. **The Date view's column**: called *No date*, placed last. `[assumed]`
   Alternatives are *Someday* (implies intent) and *Unplanned* (sits oddly
   beside Kanban's *Planned*), or placing it first. If *Tomorrow* does not fit
   five tabs at 320px, a shorter label for this column will not fix that, and
   I'll come back with measurements.
4. **A time with no day**: *At* is disabled while there is no day, and clearing
   the day clears the time. `[assumed]` The alternative is to refuse to clear
   the day while a time is set, so that clearing the time comes first.
5. **Kanban**: the Backlog, Active and Done presets set no day, and Planned →
   Backlog still writes tomorrow. `[assumed]` The alternative is that dropping
   into Backlog clears the day, reading Backlog as "not scheduled" rather than
   "not today".
6. **The calendar**: undated tasks are not drawn, and due marks cover the
   undated tasks that have a due date. `[assumed: (a)]`
   - (a) As described.
   - (b) Also a tray of undated tasks beside the grid, to drag onto a day and
     hour. It is the natural way to schedule them, and it is a feature in its
     own right; I would propose it separately.
   - (c) Also one line under the toolbar: *N open tasks have no planned day*.
7. **The landing card**: a fifth reading, *N with no date*. `[assumed]` The
   alternative is to keep *Nothing planned*, which is literally true but hides
   a full backlog.
8. **Focus's typed task**: still planned today. `[assumed]` The alternative is
   no day, since nobody picked one.
