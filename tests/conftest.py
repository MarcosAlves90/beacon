import pytest
from aiohttp.test_utils import TestClient, TestServer


@pytest.fixture
async def aiohttp_client():
    clients: list[TestClient] = []

    async def factory(app):
        client = TestClient(TestServer(app))
        await client.start_server()
        clients.append(client)
        return client

    yield factory

    for client in clients:
        await client.close()
