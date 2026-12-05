"""team/pgai_agent_kanban/api — FastAPI service sub-package.

This sub-package provides the REST API for the pgai-agent-kanban operator
interface.  It is a thin adapter over the same code the operator
scripts run: a route calls the shared ``pgai_agent_kanban.ops`` function (the
one its CLI script reaches through ``pp_run_ops``) in process and returns the
result in a JSON envelope.  Four routes start an operator script:

  GET  /dashboard/{pane}           runs the pane's dashboard render script
                                   (metrics, attention, header, status-window;
                                   the input and queue panes render in process)
  POST /operations/wake-now        runs wake-now.sh
  POST /operations/deep-verify     launches deep-verify.sh detached
  POST /operations/cold-build-now  launches cold-build-now.sh detached

Every other route calls the shared ops function in process, and still starts
a process where that function does: for example, the CM routes run git, and
GET /status, GET /board and the dashboard input pane read a project's release
tags through git.

Entry point: main.py (uvicorn entrypoint)
App factory: app.py (create_app())
Configuration: config.py (reads [api] section from kanban.cfg)

No authentication or TLS.  By default the service binds a loopback address;
``[api] localhost_only = false`` in kanban.cfg binds it beyond loopback, where
anyone who can reach the port can read the kanban and change its state.
Authentication and TLS are documented as future work.
"""
