---
title: Playtest with an AI agent
description: Run Couchmix Playtest on Linux without a paired console. Give an agent a whole game or a specific task and review the screenshots and clips it saves.
---

[Couchmix Playtest](https://github.com/couchmix/couchmix-playtest) runs your
game on a Linux computer with a GPU. You don't need a paired console.
The agent reads the screen and drives up to four virtual controllers.
The game pauses while the agent decides what to do.

## Start a playtest

In the folder with your [couchmix.json](/docs/reference/manifest/), open
an agent that can run commands and view screenshots. Paste this prompt.

```text
Set up https://github.com/couchmix/couchmix-playtest and use its skill to playtest the game in this folder. Show me the report.
```

Use a playable web build or a Linux build for your computer's processor.
You can also give the agent the path to a [packaged game](/docs/publish/package/)
ending in `.tar.gz`.

The agent explores the whole game by default. To narrow the test, add a
request to the prompt.

- “Play only the first three levels. Where did you get stuck?”
- “Test the first race with two players. Can each player steer independently?”
- “Lose a life after the first checkpoint and check where you respawn.”

## Review the results

Open `index.html` in the campaign folder to inspect the screenshots and
clips behind each finding. Read `summary.md` for what the agent covered
and what it missed. Keep the folder so you can ask the agent to resume
the test or replay a finding on a new build.

Use [a console playtest](/docs/develop/playtest/) to check performance
on the target hardware and how the controls feel in real time.
