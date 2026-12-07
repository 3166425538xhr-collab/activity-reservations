"""Minimal asynchronous client for Render's documented public REST API."""
import os

import httpx


class RenderAPI:
    def __init__(self, token: str | None = None):
        self.token = token or os.getenv("RENDER_API_KEY", "")
        if not self.token:
            raise RuntimeError("RENDER_API_KEY is required for cloud status checks")
        self.client = httpx.AsyncClient(
            base_url="https://api.render.com/v1",
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json"},
            timeout=15.0,
        )

    async def get_database(self, database_id: str) -> dict:
        response = await self.client.get(f"/postgres/{database_id}")
        response.raise_for_status()
        return response.json()

    async def get_connection_info(self, database_id: str) -> dict:
        response = await self.client.get(f"/postgres/{database_id}/connection-info")
        response.raise_for_status()
        return response.json()

    async def create_database(self, *, name: str, owner_id: str, plan: str, region: str,
                              version: str, database_name: str, database_user: str) -> dict:
        response = await self.client.post("/postgres", json={
            "name": name, "ownerId": owner_id, "plan": plan, "region": region,
            "version": version, "databaseName": database_name, "databaseUser": database_user,
            "enableHighAvailability": False,
        })
        response.raise_for_status()
        return response.json()

    async def set_service_env(self, service_id: str, key: str, value: str) -> None:
        response = await self.client.put(f"/services/{service_id}/env-vars/{key}", json={"value": value})
        response.raise_for_status()

    async def deploy_service(self, service_id: str) -> dict:
        response = await self.client.post(f"/services/{service_id}/deploys", json={"clearCache": "do_not_clear"})
        response.raise_for_status()
        return response.json()

    async def get_deploy(self, service_id: str, deploy_id: str) -> dict:
        response = await self.client.get(f"/services/{service_id}/deploys/{deploy_id}")
        response.raise_for_status()
        return response.json()

    async def delete_database(self, database_id: str) -> None:
        response = await self.client.delete(f"/postgres/{database_id}")
        if response.status_code != 404:
            response.raise_for_status()

    async def find_databases_by_name(self, name: str, owner_id: str) -> list[dict]:
        response = await self.client.get("/postgres", params={"name": [name], "ownerId": [owner_id], "limit": 100})
        response.raise_for_status()
        return [item.get("postgres", item) for item in response.json()]

    async def close(self):
        await self.client.aclose()
