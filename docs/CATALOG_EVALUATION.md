# Knowledge base context measurements

Measured locally on 2026-12-13. The comparison uses the full knowledge base
kit at `4bf055b` and the new catalog on the same synthetic Markdown. No user
files, external model calls or production deployments were involved.

## Why this design

The [GPT-6.3 migration and prompting guide](https://developers.openai.com/api/docs/guides/latest-model)
recommends evaluating prompt changes on comparable tasks. The
[OpenAI guidance on instructions and context](https://developers.openai.com/blog/rethinking-skills-and-prompts-for-gpt-6-astra)
suggests keeping the entry point small and loading task-specific information as needed.
For [long-running work](https://learn.chatgpt.com/docs/long-running-work),
the KB instructions preserve the goal, constraints and verification steps
through a short recap with source locations.

The 256K setting here is the working budget requested for the deployment.
The catalog has byte limits independent of model, client and reasoning mode.
It does not set the model or enable Persistent mode.

## Test case

The fixture had 70 pages, ten per section. The three sections `profile`,
`principles` and `voice` each contained 680 repetitions of a Russian sentence.
Each of `domain`, `library`, `lectures` and `notes` contained 2,100 repetitions.
One page had a unique marker at the end. The old kit generated routing pages,
then built the XML packs with Repomix 1.14.0. All five packs were under the
configured 80K ceiling. The new kit used the same files and looked up the
marker with `find --under knowledge/library --text`, then `read` at the
returned offset. The correct path and marker were verified.

| Text provided to the agent | XML kit | Catalog |
|---|---:|---:|
| Startup | 39,188 | 2,387 |
| Through the first answer's evidence | 79,262 | 2,492 |

The counts are estimates using `tiktoken` and `o200k_base`. They measure file
and command text only. They exclude the client prompt, tool wrappers, chat
history, reasoning and generated answers. The test used the shipped templates
with placeholders. Actual profiles, titles and status entries vary.

- Both columns include `AGENTS.md` and `STATUS.md`. The old startup adds
  `kb.config.yml` and the three profile-related folders. The second XML row
  counts the config, `core.xml` and `library.xml` without counting the same
  profile pages again.
- The new startup includes a 574-byte overview (167 tokens). The search
  result added 30 tokens and the excerpt 75. A match in the middle of a
  book can return a longer excerpt, up to 8 KiB including location and
  continuation. The smaller number here reflects a hit near the end.
- This test measures retrieval cost and correct location of one known fact.
  It cannot predict answer quality or billed usage on a particular client.

## Regression checks

Run `python3 -m pytest knowledge-base/scripts/tests/test_kb_catalog.py`.
The suite also covers 160 sections, Unicode pagination, matching inside a
single long line, repeated matches, ignored paths, symlinks, secret detection,
changed or deleted pages and failed builds. The upgrade tests start from old
instructions and preserve owner edits. For a live comparison use the same
questions from the base's `eval/QUESTIONS.md` in fresh sessions and record
source accuracy alongside usage. See [the catalog guide](../knowledge-base/05_INDEX.md).
