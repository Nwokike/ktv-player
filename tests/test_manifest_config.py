import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_flet_stack_is_pinned_and_open_with_filters_exist():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    deps = data["project"]["dependencies"]
    for dep in (
        "flet==1.2.2",
        "flet-ads==1.2.2",
        "flet-permission-handler==1.2.2",
        "flet-video==1.2.2",
    ):
        assert dep in deps

    tool = data["tool"]["flet"]
    assert tool["company"] == "Kiri"
    assert tool["artifact_name"] == "ktv"
    assert tool["bundle_id"] == "ng.kiri.ktv"
    assert data["tool"]["flet"]["linux"]["categories"] == [
        "AudioVideo",
        "Player",
        "TV",
    ]
    permissions = data["tool"]["flet"]["android"]["permission"]
    assert permissions["android.permission.READ_EXTERNAL_STORAGE"] == {
        "maxSdkVersion": "32"
    }

    filters = data["tool"]["flet"]["android"]["activity"]["intent_filter"]
    actions = [action for entry in filters for action in entry["actions"]]
    assert "android.intent.action.VIEW" in actions
    view = next(
        entry for entry in filters if "android.intent.action.VIEW" in entry["actions"]
    )
    data_entries = view["data"]
    assert any(
        item.get("scheme") == "content" and item.get("mimeType") == "video/*"
        for item in data_entries
    )
    assert any(
        item.get("scheme") == "file" and item.get("mimeType") == "video/*"
        for item in data_entries
    )
    # Video only: audio open is intentionally not advertised.
    assert not any(
        str(item.get("mimeType", "")).startswith("audio/") for item in data_entries
    )
    permissions = data["tool"]["flet"]["android"]["permission"]
    assert "android.permission.READ_MEDIA_AUDIO" not in permissions


def test_pip_is_declared_not_required_and_injected_in_both_android_jobs():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    features = data["tool"]["flet"]["android"]["feature"]
    assert features["android.software.picture_in_picture"] is False

    workflow = (ROOT / ".github/workflows/build-all.yml").read_text()
    assert workflow.count('android:supportsPictureInPicture="true"') >= 2
    assert workflow.count("ERROR: supportsPictureInPicture missing") >= 2
