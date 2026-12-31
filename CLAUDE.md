# Instructions for Claude in this repository

## Commits and pull requests

- No commit may show Claude as author, committer or co-author. Never add `Co-Authored-By: Claude`, "Generated with Claude Code", or any similar line to commit messages, pull request titles or pull request descriptions.
- Every commit made here uses this identity, as both author and committer:
  - `user.name`: `harshitashar25`
  - `user.email`: `23cs2025@rgipt.ac.in`
- Before committing, run `git config user.name` and `git config user.email`. If either differs, set it with `git config --local`. Never change the global Git config.
- Do not rewrite teammates' existing commits.
- Do not put "claude" in branch names. Work on a separate branch and open a pull request into `main`; do not push to `main` directly.
- Commit and push each finished, tested piece of work to the open pull request's branch without waiting to be asked. Never merge the pull request yourself.
- `docs/` holds local working notes and is ignored by Git. Never commit it, force-add it or quote it in a pull request.

## Evidence

- Label simulated, modelled and measured values as such. Never present simulated data as real utility data.
- Every result quoted in the docs, console or deck must trace to a file in `out/`.

## Tests

`python -m unittest discover -s tests`. Set `SETUSHARE_DB_TESTS=1` with PostgreSQL running to include the database tests.
