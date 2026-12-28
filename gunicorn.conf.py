"""Keep process-local cache invalidation consistent across Gunicorn starts and resizes."""
import os


def nworkers_changed(server, new_value, old_value):
    backend = server.cfg.env.get("CACHE_BACKEND", os.environ.get("CACHE_BACKEND", "locmem"))
    if new_value > 1 and backend.lower() == "locmem":
        server.log.warning("LocMemCache requires one worker. Configure Redis to use multiple workers.")
        server.num_workers = 1
