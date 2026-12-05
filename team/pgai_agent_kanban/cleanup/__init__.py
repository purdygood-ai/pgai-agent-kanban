"""
pgai_agent_kanban.cleanup — the temp purge's plan, the log bounds, and the unregistered-project sweep.

``temp_plan``  plans one directory of the framework temp tree -- a project
               subtree or the install-wide temp root -- in one process:
               each entry gets a decision (remove or keep) and a reason,
               by its name on the temp name list
               (:mod:`pgai_agent_kanban.lib.temp_names`), its age, its
               task's state and the agent-scratch limit
               (:func:`temp_plan.plan_directory`, module CLI
               ``python3 -m pgai_agent_kanban.cleanup.temp_plan``).

``skip_streak`` counts the purge's skipped install-wide sweeps in a row
               (module CLI ``python3 -m
               pgai_agent_kanban.cleanup.skip_streak``): the seventh writes
               one operator inbox entry, a completed sweep ends the streak.

``log_rotate`` bounds the logs for ``cleanup_logs.sh`` (module CLI
               ``python3 -m pgai_agent_kanban.cleanup.log_rotate``): each
               ``logs/cron-*.log`` over ``[cleanup] cron_log_max_bytes``
               is renamed to ``.1`` (older copies shift, ``cron_log_keep``
               kept), ``logs/pseudocron.log`` is bounded the same way but
               copied to ``.1`` and emptied in place, and only the
               ``batch_log_keep`` newest ``logs/agents/*.log`` are kept.

``unregistered`` removes, for ``cleanup.sh`` Step 2c (module CLI
               ``python3 -m pgai_agent_kanban.cleanup.unregistered``), the
               locks, records, stamps and temp subtree that name a project
               projects.cfg does not register; a lock goes only when a
               non-blocking flock on it is granted.

Planning removes nothing, signals nothing and takes no lock; the bash
purge (``temp_purge_remove`` in ``team/scripts/lib/temp_purge.sh``) carries
a plan out, its process scan included.
"""
