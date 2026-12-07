"""Loaded by gunicorn from its working directory; the other options are on the command line."""

import ssl


def ssl_context(conf, default_ssl_context_factory):  # type: ignore[no-untyped-def]
    """TLS 1.3 only (gunicorn has no option for the minimum version). Not called without --certfile."""
    context = default_ssl_context_factory()
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    return context
