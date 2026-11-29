# ABOUTME: App Platform worker that ticks the admin scheduler every minute.
# ABOUTME: This component is added to ulmg-app-prod-0 beside the web service, engine, and post-install job.

import copy


# Same fields as the other Python components on that app. App-level env vars
# (database, settings module, Spaces keys) apply here, so this dict has none.
SCHEDULED_JOBS_WORKER = {
    "name": "ulmg-scheduled-jobs",
    "github": {
        "repo": "jeremyjbowers/ulmg",
        "branch": "main",
        "deploy_on_push": True,
    },
    "run_command": 'sh -c "./bin/run_scheduled_jobs.sh"',
    "source_dir": "/",
    "environment_slug": "python",
    "instance_size_slug": "apps-d-1vcpu-1gb",
    "instance_count": 1,
}


def _is_liveup(worker):
    name = (worker.get("name") or "").lower()
    command = worker.get("run_command") or ""
    return "liveup" in name or "liveup.sh" in command


def workers_for_spec(existing):
    """Scheduler worker, with any ulmg-liveup component left out."""
    kept = []
    for worker in existing or []:
        if _is_liveup(worker) or worker.get("name") == SCHEDULED_JOBS_WORKER["name"]:
            continue
        kept.append(worker)
    kept.append(copy.deepcopy(SCHEDULED_JOBS_WORKER))
    return kept
