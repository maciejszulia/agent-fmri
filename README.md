# agent-fmri

agent-fmri reads the transcripts of running Claude Code sessions and their subagents, maps every step to a
brain system, and draws the result as an fMRI-style axial brain slice that updates once per second.

Polish version: [README.pl.md](README.pl.md).

- Left hemisphere: Opus (counting, measuring, code). Right hemisphere: Fable (planning, deciding, review).
- One Python file, standard library only, no build step, no network access beyond the local page.

## Run

```sh
python3 agent_fmri.py                  # http://127.0.0.1:8777/
python3 agent_fmri.py --port 9000 --host 127.0.0.1
python3 agent_fmri.py --selftest       # exit code 0 = all checks passed
```

Tested with Python 3.14 on Linux. The server binds to `127.0.0.1` by default; another `--host` prints a
warning, because every client that reaches the port sees session names and tool names.

## What the page shows

- Headline: the most active region and the active hemisphere.
- Axial slice in neurological convention: the left hemisphere on the left (`L: Opus`), the right one on the
  right (`R: Fable`), front at the top. Each region is a blob on the hot scale (black, red, yellow, white).
  Midline structures (brainstem, hypothalamus, thalamus, corpus callosum) are one blob each.
- Region table: every activation as a number (L, R, total).
- The 15 newest events (local time, session, model, tool, region), the session table (name, model,
  busy or idle, number of running subagents) and the 5-hour and 7-day usage bars. A subagent whose meta file
  has `finished` is not counted.

## Inputs (read only)

| File | Fields used |
|---|---|
| `~/.claude/sessions/*.json` | `name`, `pid`, `sessionId`, `status`, `updatedAt` (the `*.key` files are never read) |
| `~/.claude/projects/*/<sessionId>.jsonl` | `type`, `timestamp`, `isMeta`, `message.model`, `message.content` |
| `~/.claude/projects/*/<sessionId>/subagents/agent-*.jsonl` | same as above |
| `~/.claude/projects/*/<sessionId>/subagents/agent-*.meta.json` | `description`, `finished` |
| `~/.claude/rate_limits.json` | `five_hour` and `seven_day`: `used_percentage`, `resets_at` |

The collector reads only the lines appended since the previous second. On start it skips events older
than 120 s and reads at most the last 4 MiB of each transcript. A broken JSON line, a missing file or a
truncated file is skipped.

## Mapping

Each `thinking`, `text` or `tool_use` block of an assistant entry is 1 event; a user entry with text
(a prompt) is 1 event, except entries with `isMeta: true`; `tool_result` blocks are ignored. The first matching rule picks the region
(numbers follow the brain-systems map):

| Rule | Condition | Region |
|---|---|---|
| 0 | user prompt | thalamus, wzgórze (3) |
| 1 | `thinking` block | prefrontal cortex, kora przedczołowa (8) |
| 2 | `text` block | language areas, ośrodki mowy (13) |
| 3 | `AskUserQuestion`, `ExitPlanMode`, `EnterPlanMode`, or a tool name containing `work_state` | prefrontal cortex (8) |
| 4 | `Agent`, `SendMessage`, `ListAgents` | corpus callosum, ciało modzelowate (14) |
| 5 | `CronCreate`, `CronDelete`, `CronList`, `Skill`, `ScheduleWakeup` | basal ganglia, jądra podstawy (9) |
| 6 | tool name containing `claude-mem` | hippocampus, hipokamp (5) |
| 7 | `Read`, `Grep`, `Glob`, `WebFetch`, `WebSearch`, `ToolSearch`, or a name starting with `mcp__` | sensory cortex, kora czuciowa (4) |
| 8 | `Edit` or `Write` on a path containing `/memory/`, `CLAUDE.md` or `AGENTS.md` | neuroplasticity, neuroplastyczność (16) |
| 9 | `Edit` or `Write` on a path containing `/dziennik/` | hippocampus (5) |
| 10 | `Edit` or `Write` on a path containing `silverbullet/space` | neocortex, kora nowa (7) |
| 11 | `Edit`, `Write`, `NotebookEdit` on any other path | motor cortex, kora ruchowa (18) |
| 12 | `Bash` command with the words `git push`, `gh`, `glab`, `curl` or `ssh` | corpus callosum (14) |
| 13 | `Bash` command with the word `selftest`, `pytest`, `test`, `pklint` or `lint` | cerebellum, móżdżek (10) |
| 14 | `Bash` command with the word `ntfy` | amygdala, ciało migdałowate (11) |
| 15 | any other `Bash` command and any other tool | motor cortex (18) |

Two regions carry a steady signal from 0 to 1 instead of events: the hypothalamus (2) shows the 5-hour usage
limit and the brainstem (1) shows the share of sessions that are busy. Both are drawn on a blue scale of their
own, so a state never looks like event activation. Sleep (6), reward (12), blood-brain
barrier (15) and glymphatic system (17) have no rule yet and are drawn as dark dashed blobs.

## Hemispheres and decay

A model id containing `opus` feeds the left hemisphere, one containing `fable` feeds the right one, and any
other model splits the event in half. Every event adds 1.0 to its region, and the activation decays
exponentially with a 15 s half-life:

$$a(t) = \sum_i w_i \, 2^{-(t - t_i)/15\,\mathrm{s}}$$

where $t_i$ is the time of event $i$ and $w_i$ its weight in the hemisphere (1, 0.5 or 0). A midline blob
shows the sum of both hemispheres. A blob turns white at an activation of 8; the two steady regions use
their own 0 to 1 range.

## Endpoints

| Path | Content |
|---|---|
| `/` | the page |
| `/events` | Server-Sent Events, 1 JSON frame per second; each connection ends after 5 frames and the browser reconnects after 1 s |
| `/state` | the same JSON as 1 response, for tests |

Every response sends `Cache-Control: no-store`. A request with a `Host` header other than the bind address,
`127.0.0.1`, `localhost` or `::1` gets 403, which blocks DNS rebinding. With `--host 0.0.0.0` or
`--host ::` this check is off.

## Privacy

Tool input (commands, paths, arguments) is read only to classify an event and is never stored, logged or
sent. The page and every response carry only time, session name or subagent description, model, block
kind, tool name, region and numbers. Session names, subagent descriptions and tool names are inserted into
the page with `textContent`.

## License

MIT, see [LICENSE](LICENSE).
