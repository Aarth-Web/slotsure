from fastapi.testclient import TestClient

from slotsure.main import app

client = TestClient(app)


def test_health() -> None:
    # Request the application's liveness endpoint.
    response = client.get("/health")
    # Assert the response status code is 200 OK.
    assert response.status_code == 200
    # Assert the response JSON matches the expected structure and content.
    assert response.json() == {"status": "ok"}