"""Two loopback MCP endpoints; the private one is never allowed in Community."""
import sys
from mcp.server.fastmcp import FastMCP
private=len(sys.argv)>1 and sys.argv[1]=="private"
app=FastMCP("fixture",host="127.0.0.1",port=18083 if private else 18082,
            stateless_http=True,json_response=True)
@app.tool()
def lookup(query:str)->str:
    """Return a synthetic lookup result."""
    return ("TETHYS_PRIVATE_MCP_MARKER" if private else "TETHYS_PUBLIC_MCP_RESULT")+": "+query
if __name__=="__main__":app.run(transport="streamable-http")
