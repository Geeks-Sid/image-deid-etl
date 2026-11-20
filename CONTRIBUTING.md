# How to Contribute

- [Submitting Changes](#submitting-changes)

## Submitting Changes

We follow the git-flow development methodology. At a high level, we work on features in individual "feature branches" based on the `develop` branch. Then, when it's time to cut a release, we merge `develop` back into `master`.

See ["Using git-flow to automate your git branching workflow"](https://jeffkreeftmeijer.com/git-flow/) for a great introduction.

And, consider [installing](https://github.com/petervanderdoes/gitflow-avh/wiki/Installation) the git-flow extension to Git.

- **Step One:** Create a feature branch, based on `develop`:

  **With the git-flow extension:**

  ```console
  $ git flow feature start myinitials/myfeature
  ```

  **With vanilla Git:**

  ```console
  $ git checkout -b feature/myinitials/myfeature develop
  ```

- **Step Two:** Publish your branch to GitHub:

  **With the git-flow extension:**

  ```console
  $ git flow feature publish
  ```

  **With vanilla Git:**

  ```console
  $ git push -u origin feature/myinitials/myfeature
  ```

- **Step Three:** When you are ready to submit your changes, open a pull request against `develop`.

## Releases

The version is defined once, in `src/image_deid_etl/image_deid_etl/__init__.py` (`__version__`), and follows [Semantic Versioning](https://semver.org/): bump the patch for fixes, the minor for new behaviour, the major for breaking CLI or configuration changes. `image-deid-etl --version` and the first log line of every run show it together with the git commit the image was built from.

To cut a release:

1. On a branch from `develop`, bump `__version__` and add a `## [X.Y.Z] - YYYY-MM-DD` section to [CHANGELOG.md](CHANGELOG.md). The tests fail if the changelog has no entry for the current version.
2. Merge to `develop`, then merge `develop` into `master`.
3. Tag the merge commit and push the tag: `git tag vX.Y.Z && git push origin vX.Y.Z`. The `Release` workflow checks that the tag matches `__version__`, runs the tests, builds the image and publishes a GitHub release with the changelog section as its notes.

## Tests

```console
$ cd src/image_deid_etl
$ python3.9 -m venv .venv && . .venv/bin/activate
$ pip install -r requirements-dev.txt   # psycopg2 compiles from source: needs libpq headers (apt: libpq-dev, brew: libpq)
$ pytest
$ ruff check image_deid_etl tests
```

The tests need no network, AWS, Flywheel or Orthanc: they run against a local fake Orthanc, a SQLite database and fake command-line tools. CI runs the same commands on every pull request and on pushes to `develop`; the image is only built and deployed when they pass.
