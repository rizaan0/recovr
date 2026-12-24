def pytest_configure(config):
    config.addinivalue_line("markers", "docker: requires a local Docker engine")
