# core/mcp_loader.py
from langchain_mcp_adapters.client import MultiServerMCPClient
import logging

log = logging.getLogger("DeepgramARI-RT")

MCP_TOOL_ALLOWLIST = {
    "create_ticket",
    "get_organization_data",
    "list_recent_organization_tickets",
    "list_tickets",
    "get_ticket_detail",
    "update_ticket_status",
    "get_classifications",
    "set_ticket_priority",
    "classify_ticket",
    "assign_ticket",
    "list_agents",
    "list_departments",
}

async def load_secretia_mcp_tools(access_token: str):
    client = MultiServerMCPClient(
        {
            "secretia": {
                "transport": "http",
                "url": "https://mcp.secretia.es/mcp",
                "headers": {
                    "Authorization": f"Bearer {access_token}",
                },
            }
        }
    )
    tools = await client.get_tools()
    #log.info("tools cargadas del mcp %s", tools)
    tools = [t for t in tools if t.name in MCP_TOOL_ALLOWLIST]
    return client, tools
