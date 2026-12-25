"""Run as python -m scripts.plate_forward on the platform host."""
import asyncio
import json
import sys
from pathlib import Path

from sqlalchemy import select

from config.settings import settings
from database import AsyncSessionLocal
from models.gpu_server import GpuServer
from services.gpu_servers import connection


async def main():
    async with AsyncSessionLocal() as db:
        server = (await db.scalars(select(GpuServer).where(
            GpuServer.tenant_id == settings.DEFAULT_TENANT_ID, GpuServer.enabled,
            GpuServer.host == '172.22.132.167', GpuServer.jump_host == '10.11.12.123',
        ))).one()
        payload = json.dumps(connection(server)).encode()
    args = [settings.GPU_SSH_NODE_BINARY, str(Path(__file__).with_name('plate_tunnel.mjs')),
            settings.GPU_SSH_MANAGER_ENTRY]
    if '--check' in sys.argv:
        args.append('--check')
    child = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.PIPE)
    await child.communicate(payload)
    return child.returncode


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
