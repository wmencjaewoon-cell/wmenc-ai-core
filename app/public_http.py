import asyncio
import socket
from ipaddress import ip_address


async def public_ipv4(host: str) -> str | None:
    """Resolve an approved host so the HTTPS client can pin a public address."""
    records = await asyncio.get_running_loop().getaddrinfo(host, 443, family=socket.AF_INET, type=socket.SOCK_STREAM)
    addresses = [ip_address(record[4][0]) for record in records]
    if not addresses or any(not address.is_global or address.is_multicast or address.is_reserved for address in addresses):
        return None
    return str(addresses[0])
