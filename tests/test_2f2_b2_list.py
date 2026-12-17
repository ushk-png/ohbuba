"""2F-2 B2: 민감 경로 목록 보충. 문자열 판정이라 파일을 만들거나 읽지 않는다."""

from __future__ import annotations

import pytest

from ohbuba.safety.paths import is_sensitive_path


@pytest.mark.parametrize("path", [
    "~/.azure", "~/.azure/x", "/home/u/.azure/accessTokens.json",
    "oauth.json", "proj/conf/oauth.json", "credentials", "a/b/credentials", "credentials.json", "~/x/Credentials.JSON",
    "--file=credentials.json",
    "~/.kube", "~/.kube/config", "~/.kube/other-config", "~/.kube/tokens/x", "~/.kube/cache-of-mine/x",
    "~/.local/share/keyrings", "/home/u/.local/share/keyrings/login.keyring",
    r"C:\Users\u\AppData\Roaming\Microsoft\Credentials", r"C:\Users\u\AppData\Local\Microsoft\Credentials\ABCD",
    "~/AppData/Roaming/Microsoft/Credentials/x",
])
def test_added_locations_are_sensitive(path):
    assert is_sensitive_path(path), path


@pytest.mark.parametrize("path", [
    ".env.example", "conf/.env.sample", "credentials_helper.py", "my_credentials_doc.md", "credentials.json.example",
    "oauth.json.md", "myoauth.json", "docs/azure.md", "my.azure.txt",
    "~/.kube/cache", "~/.kube/cache/discovery/x.json", "~/.kube/http-cache/abc",
    "~/.local/share/keyrings-notes", "AppData/Roaming/Microsoft/Windows/x",
])
def test_look_alikes_and_examples_stay_not_sensitive(path):
    assert not is_sensitive_path(path), path
