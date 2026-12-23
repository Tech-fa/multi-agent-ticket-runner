from trun_cli.log_scrub import scrub_host_paths


def test_scrub_host_paths():
    assert scrub_host_paths("/home/dev/.trun/work/S-1-a1b2c3/repo/src/a.ts") == "src/a.ts"
    assert scrub_host_paths(r"C:\Users\bob\.trun\work\RUN-1-abc\repo\src\a.ts") == r"src\a.ts"
    assert scrub_host_paths("/Users/alice/Downloads/file.zip") == "[home]/Downloads/file.zip"
    assert scrub_host_paths("~/.trun/mirrors/demo.git") == "[trun]"
    assert "alice" not in scrub_host_paths("/Users/alice/.cursor/skills-cursor/foo/SKILL.md")