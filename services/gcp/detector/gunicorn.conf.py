"""Gunicorn settings for the detector (Cloud Run starts it with this file, see Dockerfile)."""


def post_worker_init(worker):
    # Start loading the models as soon as the worker exists, before the startup probe passes.
    import main
    main.start_warm_up()
