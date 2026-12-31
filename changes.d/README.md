# Changelog fragments

Each pull request with a user-visible change adds one file here instead of
editing `CHANGELOG.md`. Separate files never conflict, so PRs can merge in any
order.

Name the file after the issue it fixes, `NNN.txt`, or a short slug when there
is no issue. Write the entry as it should read in the release notes, in the
form `CHANGELOG.md` uses:

    Fix `vncdo` spinning at 100% CPU when an RFB 3.8 server refuses
    authentication with an empty reason string; it now exits 3 (@sibson, #262)

A change that breaks a script, a `.vdo` file or a Python caller starts with
`[BREAKING]`, says in one sentence what broke, and ends "see Upgrading",
with no URL. The steps go under a heading in `docs/upgrading.md`, in its
`## Unreleased` section (add the section if it is missing). `[WARNING]`
marks a change users will notice that does not break what worked.
`specs/docs-structure.md` has the rule. Raising the minimum Python version is
not breaking: pip keeps an older Python on a release that supports it.

Wrap lines however you like; they are joined into one line and a leading `- `
is added for you. `make release-preview` shows every fragment as the
release notes will have it. The release PR writes them into `CHANGELOG.md`
under the new version, sorted by file name, and deletes them in the release
commit.
