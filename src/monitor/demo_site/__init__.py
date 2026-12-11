"""Built-in local B2B target range for `monitor demo` and offline tests (spec 2.1).

Public API for tests:
    from monitor.demo_site import DemoServer, TEST_ROUTES, DEMO_ROUTES
    with DemoServer(port=0) as srv:          # 127.0.0.1, OS-assigned port
        srv.url("/test/gone/404")
        srv.set_round(2)
        srv.reset()                          # clears per-key counters used by /test/flaky
"""

from .server import DEMO_ROUTES, TEST_ROUTES, DemoServer, demo_targets_file, start_demo_server

__all__ = ["DEMO_ROUTES", "TEST_ROUTES", "DemoServer", "demo_targets_file", "start_demo_server"]
