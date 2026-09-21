"""The acquisition collector: poller, write-ahead spool, uploader.

Kept as its own service package (project_description §58) because it is the one
component whose downtime destroys data permanently -- the archive can be
re-fetched, a live observation that was never spooled is gone. It therefore
deploys, restarts and fails independently of the pipeline and the read API.

It imports `airops.contracts` and nothing else from the project. That is the
"NO shared deps" rule read properly: the frame format is a contract both sides
must agree on, while the pipeline, the CLI and the ClickHouse client are not
this service's business. The import-linter contracts in pyproject.toml enforce
exactly that.
"""
