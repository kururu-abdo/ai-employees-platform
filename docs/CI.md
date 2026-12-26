# CI

Add as `.github/workflows/ci.yml` in the repo (kept here as documentation
because the publishing integration cannot write workflow files):

```yaml
name: CI
on: [push, pull_request]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: {python-version: "3.12"}
      - run: pip install -r requirements.txt httpx
      - run: python -m unittest discover -s tests -v
```
