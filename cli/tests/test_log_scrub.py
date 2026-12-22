from trun_cli.log_scrub import scrub_host_paths


def test_scrub_host_paths():
    assert scrub_host_paths("/home/dev/.trun/work/S-1-a1b2c3/repo/src/a.ts") == "src/a.ts"