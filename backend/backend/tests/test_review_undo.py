from datetime import datetime
from uuid import uuid4

import pytest
from models import Annotation, Asset
from services.auth import create_access_token


@pytest.mark.asyncio
async def test_undo_last_manual_review(
    client, auth_headers, test_asset, test_project, test_db
):
    row = Annotation(
        asset_id=test_asset.id,
        version=1,
        is_latest=True,
        annotation_data={"boxes": []},
        review_status="pending",
    )
    test_db.add(row)
    await test_db.commit()
    base = "/api/annotations"
    path = f"{base}/{row.id}"

    def last():
        return client.get(
            base + "/review/last",
            params={"project_id": str(test_project.id)},
            headers=auth_headers,
        ).json()

    def undo(event):
        return client.post(
            path + "/undo-review", params={"event_id": event}, headers=auth_headers
        )

    assert last() is None
    for approve in (True, False):
        res = client.post(
            path + "/review",
            json={"approved": approve, "kind": "detection"},
            headers=auth_headers,
        )
        assert res.status_code == 200, res.text
        decision = last()
        assert decision["restore"] == "pending" and decision["annotation_id"] == str(
            row.id
        )
        assert undo(uuid4()).status_code == 409
        result = undo(decision["event_id"])
        assert result.status_code == 200, result.text
        data = result.json()
        assert data["review_status"] == "pending" and data["reviewed_at"] is None
        assert data["version"] == 1 and data["annotation_data"]["boxes"] == []
        assert last() is None and undo(decision["event_id"]).status_code == 409
    await test_db.refresh(test_project)
    assert test_project.reviewed_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["approved", "rejected"])
async def test_review_time_order_and_neighbors(
    client, auth_headers, test_project, test_db, status
):
    assets = []
    for i in range(3):
        asset = Asset(
            project_id=test_project.id,
            original_name=f"{i}.jpg",
            blob_path=f"{i}.jpg",
            content_hash=f"review-{i}",
            file_size=1,
            source_type="upload",
            created_at=datetime(2026, 1, i + 1),
        )
        test_db.add(asset)
        await test_db.flush()
        test_db.add(
            Annotation(
                asset_id=asset.id,
                version=1,
                is_latest=True,
                annotation_data={"boxes": []},
                review_status=status,
                reviewed_at=datetime(2026, 2, 3 - i) if i != 2 else None,
            )
        )
        assets.append(str(asset.id))
    await test_db.commit()
    args = dict(project_id=str(test_project.id), review_status=status)

    def read(path, **params):
        r = client.get("/api/" + path, headers=auth_headers, params=params)
        assert r.status_code == 200, r.text
        return r.json()

    assert [r["id"] for r in read("assets", **args)["items"]] == assets
    assert [
        r["id"] for r in read("assets", project_id=args["project_id"])["items"]
    ] == assets[::-1]
    first = read("annotations", **args, page_size=1)["items"][0]
    assert first["asset_id"] == assets[0]
    assert (
        read("annotations", **args, page=2, page_size=1, after_id=first["id"])["items"][
            0
        ]["asset_id"]
        == assets[1]
    )
    for quick in (True, False):
        nav = read(f"assets/{assets[1]}/neighbors", review_status=status, quick=quick)
        assert nav["previous_id"] == assets[0] and nav["next_id"] == assets[2]


def test_undo_conflicting_edits(client, auth_headers, test_asset, test_superuser):
    token = create_access_token(
        dict(
            user_id=test_superuser.id,
            tenant_id=test_superuser.tenant_id,
            username=test_superuser.username,
        )
    )
    other = {"Authorization": "Bearer " + token}
    base = "/api/annotations"
    box = {"x": 4, "y": 5, "width": 10, "height": 12, "label": "人"}
    row = client.post(
        base,
        headers=auth_headers,
        json={"asset_id": str(test_asset.id), "annotation_data": {"boxes": [box]}},
    ).json()
    path = base + "/" + row["id"]

    def last(headers):
        return client.get(
            base + "/review/last",
            headers=headers,
            params={"project_id": str(test_asset.project_id)},
        )

    def undo(headers, event):
        return client.post(
            path + "/undo-review", headers=headers, params={"event_id": event}
        )

    first = client.post(
        path + "/review", headers=auth_headers, json={"approved": True, "comment": "ok"}
    ).json()
    event = last(auth_headers).json()["event_id"]
    assert undo(other, event).status_code == 409
    result = client.post(
        path + "/review",
        headers=other,
        json={"approved": False, "expected_status": "approved"},
    )
    assert result.status_code == 200, result.text
    assert last(auth_headers).status_code == 409
    assert undo(auth_headers, event).status_code == 409
    restored = undo(other, last(other).json()["event_id"]).json()
    for key in ("review_status", "reviewer_id", "reviewed_at", "review_comment"):
        assert restored[key] == first[key]
    history = client.get(f"{base}/assets/{test_asset.id}/events", headers=auth_headers)
    assert (
        history.status_code == 200
        and "undo_review" in history.text
        and "undo_state" not in history.text
    )
    changed = client.put(
        path,
        headers=auth_headers,
        json={"base_version": 1, "annotation_data": {"boxes": [{**box, "x": 8}]}},
    )
    assert changed.status_code == 200
    assert last(auth_headers).status_code == 409
    assert undo(auth_headers, event).status_code == 409
