"""Actual HTTP -> service -> isolated SQLAlchemy DB -> response integration test."""
def test_api_create_conflict_list_and_summary(client, booking_payload):
    created = client.post("/reservations", json=booking_payload)
    assert created.status_code == 201
    assert created.json()["event_name"] == "Python Study Group"

    conflict = dict(booking_payload, event_name="Conflicting workshop")
    assert client.post("/reservations", json=conflict).status_code == 409

    response = client.get("/reservations?room=Room%20A")
    assert response.status_code == 200
    assert len(response.json()) == 1
    summary = client.get("/summary/stats").json()
    assert summary == {"reservation_count": 1, "total_attendees": 12, "rooms": {"Room A": 12}}


def test_api_validation_and_update(client, booking_payload):
    invalid = dict(booking_payload, ends_at="2030-04-10T09:00:00+08:00")
    assert client.post("/reservations", json=invalid).status_code == 422
    created = client.post("/reservations", json=booking_payload).json()
    changed = dict(booking_payload, event_name="Updated study group", attendees=15)
    assert client.patch(f"/reservations/{created['id']}", json=changed).json()["attendees"] == 15
    assert client.patch("/reservations/999", json=changed).status_code == 404
