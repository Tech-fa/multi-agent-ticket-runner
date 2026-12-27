from trun_cli.client import Api
from trun_cli.log_scrub import (
    looks_secret_env,
    scrub_host_paths,
    scrub_secrets,
    secrets_from_env,
)


GITHUB = "ghp_TESTTOKENVALUE0123456789abcdef12"
GHO = "gho_TESTTOKENVALUE0123456789abcdef12"
GHU = "ghu_TESTTOKENVALUE0123456789abcdef12"
GHS = "ghs_TESTTOKENVALUE0123456789abcdef12"
GH_PAT = "github_pat_11AAAAAAA0TESTTOKENVALUE0123456789abcdef"
OPENAI = "sk-proj-TESTTOKENVALUE0123456789abcdef"
ANTHROPIC = "sk-ant-api03-TESTTOKENVALUE0123456789abcdef"
AWS = "AKIAIOSFODNN7EXAMPLE"
SLACK = "xoxb-TESTTOKENVALUE0123456789abcd"
COMMIT = "9f3c2a1b0e8d7c6b5a4938271605f4e3d2c1b0a9"
PEM = (
    "-----BEGIN RSA PRIVATE KEY-----\n"
    "MIIEowIBAAKCAQEAtestkeymaterial0123456789abcdef\n"
    "-----END RSA PRIVATE KEY-----"
)


def test_scrub_host_paths():
    assert scrub_host_paths("/home/dev/.trun/work/S-1-a1b2c3/repo/src/a.ts") == "src/a.ts"
    assert scrub_host_paths(r"C:\Users\bob\.trun\work\RUN-1-abc\repo\src\a.ts") == r"src\a.ts"
    assert scrub_host_paths("/Users/alice/Downloads/file.zip") == "[home]/Downloads/file.zip"
    assert scrub_host_paths("~/.trun/mirrors/demo.git") == "[trun]"
    assert "alice" not in scrub_host_paths("/Users/alice/.cursor/skills-cursor/foo/SKILL.md")
    assert "alice" not in scrub_host_paths("/Users/alice/.grok/sessions/x.json")
    assert scrub_host_paths("/Users/alice/.grok/sessions/x.json") == "[grok]"


def test_scrub_github_tokens_by_shape():
    for token in (GITHUB, GHO, GHU, GHS, GH_PAT):
        out = scrub_secrets("printed " + token + " here")
        assert token not in out
        assert "[redacted]" in out


def test_scrub_sk_and_sk_ant_keys():
    assert OPENAI not in scrub_secrets("key " + OPENAI)
    assert ANTHROPIC not in scrub_secrets("key " + ANTHROPIC)
    assert "[redacted]" in scrub_secrets(OPENAI)
    assert "[redacted]" in scrub_secrets(ANTHROPIC)


def test_scrub_aws_key_id():
    assert AWS not in scrub_secrets("id " + AWS)
    assert "[redacted]" in scrub_secrets("id " + AWS)


def test_scrub_slack_token():
    assert SLACK not in scrub_secrets("slack " + SLACK)
    assert "xoxp-TESTTOKENVALUE0123456789abcd" not in scrub_secrets(
        "xoxp-TESTTOKENVALUE0123456789abcd"
    )


def test_scrub_private_key_block():
    text = "before\n" + PEM + "\nafter"
    out = scrub_secrets(text)
    assert "BEGIN RSA PRIVATE KEY" not in out
    assert "MIIEowIBAAKCAQEAtestkeymaterial0123456789abcdef" not in out
    assert "before" in out and "after" in out
    assert "[redacted]" in out


def test_scrub_authorization_headers():
    bearer = scrub_secrets("Authorization: Bearer super-secret-bearer-token")
    basic = scrub_secrets("Authorization: Basic dXNlcjpwYXNzd29yZA==")
    assert "super-secret-bearer-token" not in bearer
    assert "dXNlcjpwYXNzd29yZA==" not in basic
    assert "Authorization: Bearer [redacted]" in bearer
    assert "Authorization: Basic [redacted]" in basic


def test_scrub_authorization_headers_keeps_json_chat_lines():
    import json

    for text in (
        "Authorization: Bearer super-secret-bearer-token",
        "Authorization: Basic dXNlcjpwYXNzd29yZA==",
    ):
        line = json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
        out = scrub_secrets(line)
        parsed = json.loads(out)
        shown = parsed["message"]["content"][0]["text"]
        assert "super-secret-bearer-token" not in out
        assert "dXNlcjpwYXNzd29yZA==" not in out
        assert "[redacted]" in shown


def test_scrub_password_in_url():
    out = scrub_secrets("connect postgres://alice:s3cret-password@db.internal:5432/app")
    assert "s3cret-password" not in out
    assert "postgres://alice:[redacted]@db.internal:5432/app" in out


def test_ordinary_words_and_commit_ids_are_untouched():
    text = "the token expired; use the deploy key; commit " + COMMIT
    assert scrub_secrets(text) == text
    assert scrub_secrets("password reset for the user") == "password reset for the user"


def test_looks_secret_env_names():
    assert looks_secret_env("GITHUB_TOKEN")
    assert looks_secret_env("MY_SECRET")
    assert looks_secret_env("DB_PASSWORD")
    assert looks_secret_env("MAIL_PASSWD")
    assert looks_secret_env("AWS_ACCESS_KEY_ID")
    assert looks_secret_env("GOOGLE_CREDENTIALS")
    assert looks_secret_env("SENTRY_DSN")
    assert looks_secret_env("DATABASE_URL")
    assert not looks_secret_env("PATH")
    assert not looks_secret_env("HOME")
    env = {
        "GITHUB_TOKEN": "short",
        "SHOP_API_TOKEN": "env-secret-value-99",
        "PATH": "/usr/bin",
        "DATABASE_URL": "postgres://u:p@localhost/db",
    }
    found = secrets_from_env(env)
    assert "env-secret-value-99" in found
    assert "postgres://u:p@localhost/db" in found
    assert "short" not in found
    assert "/usr/bin" not in found


def test_client_scrubs_registered_and_shaped_secrets():
    api = Api("https://t.example", "tr_live_token_value_123456")
    api.add_secret(api.token)
    api.add_secret("env-secret-value-99")
    assert "tr_live_token_value_123456" not in api.scrub("token tr_live_token_value_123456")
    assert "env-secret-value-99" not in api.scrub("printed env-secret-value-99")
    assert GITHUB not in api.scrub("printed " + GITHUB)


def test_client_requests_stay_json_when_secrets_are_scrubbed():
    import json

    import httpx

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"run_id": "r", "notice": "ok"})

    api = Api("https://t.example", "tr_live_token_value_123456",
              http=httpx.Client(transport=httpx.MockTransport(handler)))
    quoted = 'p@ss"word\\value'
    api.add_secret(quoted)
    api.log("run_x", ["Authorization: Bearer super-secret-bearer-token", "printed " + quoted,
                      "-----BEGIN RSA PRIVATE KEY-----",
                      "MIIEowIBAAKCAQEAtestkeymaterial0123456789abcdef",
                      "-----END RSA PRIVATE KEY-----"])
    api.report_need_help("run_x", "failed: Authorization: Bearer super-secret-bearer-token")
    api.report_done("run_x", ["https://github.com/a/b/pull/1"], "npm test",
                    "Authorization: Basic dXNlcjpwYXNzd29yZA==")
    bodies = [json.loads(r.content) for r in seen]
    log_text = "\n".join(bodies[0]["lines"])
    assert "super-secret-bearer-token" not in log_text
    assert quoted not in log_text
    assert "MIIEowIBAAKCAQEAtestkeymaterial0123456789abcdef" not in log_text
    assert "[redacted]" in log_text
    assert "super-secret-bearer-token" not in bodies[1]["note"]
    assert "dXNlcjpwYXNzd29yZA==" not in bodies[2]["test_output"]


def test_secret_split_across_two_batches_of_one_line():
    from trun_cli.log_scrub import scrub_uploaded_log

    first, carry = scrub_uploaded_log("the key is " + GITHUB[:18], "")
    second, carry = scrub_uploaded_log(GITHUB[18:] + " done", carry)
    third, _ = scrub_uploaded_log("", carry, final=True)
    joined = first + second + third
    assert GITHUB not in joined
    assert GITHUB[:18] not in joined
    assert "[redacted]" in joined
