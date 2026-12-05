"""Stand-ins for what kubed-mcp has specified and not yet released.

Hotline is written against kubed-mcp's next releases. Each module here has the call
shape of the kubed-mcp name it stands for and as little behind it as boots, so the
rest of Hotline is already in its final form. When a release ships, the stand-in is
deleted and its imports point at ``kubed.mcp``. Nothing here grows a feature.

- ``state.Docket``: ``Inject[Docket]`` from the tasks component (QUE-2),
  kubed-io/quick-mcp#111.
- ``routes.route``, ``Param``, ``Error``: ``mcp.route`` (OAS-2),
  kubed-io/quick-mcp#117.
"""
