# Contributing

Thanks for wanting to help. Bug reports, numbers from your own town and small fixes are all welcome.

## Reporting a bug

Open an issue with the **Bug report** form. The most useful things to include:

- What you pressed, what you expected, and what happened.
- Manual or Fully automated (with the helper), and the helper version if you use it.
- For anything about a harvest: your screen size and refresh rate, and the game version if you know it.
- For a harvest that went wrong: the job's report. When a helper job stops, the web app offers **Report a bug**, which
  sends that job's record, log and frames (your save only if you tick it).

Please do not attach your save to a public issue: it is your game's own file, and issues are public. If a save is
needed, the maintainer will ask for it privately.

## Numbers from your town

The planner is only as good as its model of the game. A harvest whose actual gold, stone, wheat and wood land outside
the planner's forecast is worth an issue: say which layout, which aim mode (by hand or by the helper), and the numbers
the game showed.

## Changing the code

The code is developed in a private repository and exported here, so a pull request is merged by hand into that source
and comes back with the next export. It still goes through a normal pull request here first.

1. Set up as in [Building from source](README.md#building-from-source) and run the tests for what you change:
   - the engine: `cd engine-rs && cargo test --release`
   - the site: `cd web && npm test` (typecheck and app tests)
   - the helper: `python3 -m helper selftest`
2. Keep a change to one thing, with a test that fails without it.
3. Nothing from the game itself: no art, audio, text or files from the game install. The data files hold only the
   numbers the planner computes with (see [tools/README.md](tools/README.md#regenerating-the-game-data)).
4. Nothing personal: no saves, Steam ids, usernames or paths from your own PC in code, tests or fixtures.

By sending a contribution you agree that it is published under the project's [MIT licence](LICENSE).

## Behaviour

Be kind and stay on the topic. See the [code of conduct](CODE_OF_CONDUCT.md).
