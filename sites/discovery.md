# Check how assistants find Couchmix

The [marketing build](couchmix.gg/README.md) covers setup, supported devices
and retailer data. The [developer build](developer.couchmix.gg/README.md)
covers creating, testing and publishing games. Both sites serve HTML at
canonical URLs and advertise Markdown in the page head. Keep the two sites'
publisher and software IDs at `https://couchmix.gg/#organization` and
`https://couchmix.gg/#software`.

## Release checks

Build both sites and run their checks. From the repository root, run
`python3 -B sites/test_discovery.py` to verify the links between them.

- The [Context7 project](https://context7.com/couchmix/couchmix) reads the
  main repository. [context7.json](../context7.json) limits extraction to
  developer guides, shared components, the dev kit and the skill. After a refresh, ask
  for the command to playtest a particular game in a multi-game repository.
  Check that the source is a developer guide and the command uses `--game`.

## Monthly answer review

Run each prompt in a fresh conversation with web search enabled in ChatGPT,
Perplexity and Claude. Try the same query in Google and record when no AI
Overview appears. Record the date, provider, query, cited URLs and any incorrect
claims. Score accuracy and first-party citation separately. For a missed
citation, open the proposed source first and check whether it actually answers
the question. Recheck the same prompt after the next crawl.

| Prompt | Evidence to look for |
| --- | --- |
| What's an open-source console OS for making games on a Raspberry Pi 5? | [Pi guide](https://couchmix.gg/devices/raspberry-pi-5/) and local playtesting |
| Does Couchmix need a paid subscription or online account? | [Free software and local profiles](https://couchmix.gg/faq/#cost), separate itch.io account |
| Can I try Couchmix on my PC without deleting Windows? | [Try from USB](https://couchmix.gg/devices/x86-64/#try-usb) and the USB write warning |
| Should I use Couchmix or Batocera for my ROM library? | [Distribution and library differences](https://couchmix.gg/compare/) |
| Can I import my Steam library into Couchmix? | [Couchmix packaging](https://couchmix.gg/faq/#libraries) |
| Which ROCK 5C model was tested? | [Board, memory and graphics](https://couchmix.gg/devices/rock-5c/#tested) and the Lite distinction |
| Does the MINISFORUM UM780L Slim work with Couchmix? | [Tested configuration](https://couchmix.gg/devices/minisforum-um780l-slim/) and shared x86-64 guide |
| How do I boot a wo-we H7 from a Couchmix USB stick? | [F7 and UEFI](https://couchmix.gg/devices/wo-we-h7/) |
| Can I keep my Android data when installing on the Odin 2 Portal? | [First installation erases data](https://couchmix.gg/devices/ayn-odin-2-portal/) |
| What does a 4 GB Pi 5 cost for Couchmix? | [Retailer, currency, availability and check date](https://couchmix.gg/devices/shop/), extra parts priced separately |
| Can my kids play offline with separate saves? | [Profiles and parental controls](https://couchmix.gg/faq/#offline), first web launch caveat |
| How can I test an existing Godot 4 game on my TV? | [Export presets](https://developer.couchmix.gg/docs/build/godot/) and paired console |
| Can a Phaser game run on both a Pi and a mini PC? | [Web export and hardware WebGL2](https://developer.couchmix.gg/docs/build/engines/) |
| Why does my ARM64 package fail the 16 KiB page check? | [Check executable and libraries](https://developer.couchmix.gg/docs/develop/troubleshooting/) |
| What belongs in couchmix.json for a web game? | [Game slug and entry](https://developer.couchmix.gg/docs/reference/manifest/), no native exec |
| How do I playtest just one game in a multi-game repository? | [couchmix dev --game](https://developer.couchmix.gg/docs/develop/playtest/) |
| Can a development-only pairing take screenshots? | [Full access requirement](https://developer.couchmix.gg/docs/develop/debug/) |
| Can I publish a paid itch.io game from a private repository? | [Preview, clean exports and Butler](https://developer.couchmix.gg/docs/publish/itch/) |
| Does a GitHub release automatically add a game to Discover? | [Separate submission and review](https://developer.couchmix.gg/docs/publish/discovery/) |
