# Lesson 1: the smallest useful FastAPI app.
#
# Run it from the k3s-mcp folder with:
#   python -m uvicorn app.main:app --reload --port 8000
#
# "app.main:app" means: in the package "app", open the module "main.py",
# and use the variable named "app" inside it.

from fastapi import FastAPI
from mcp.server.mcpserver import MCPServer
from kubernetes import client, config
from contextlib import asynccontextmanager
import os 
import secrets
from fastapi import Request
from fastapi.responses import JSONResponse

MCP_TOKEN = os.environ["MCP_TOKEN"]  # Get the MCP token from an environment variable 

# This object IS your web application. Every route you add hangs off it.
@asynccontextmanager
async def lifespan(app):
    async with mcp.session_manager.run():
        yield
app = FastAPI(title="k3s MCP", lifespan=lifespan)
mcp = MCPServer("k3s-mcp")
mcp_app = mcp.streamable_http_app(stateless_http=True)
# config.load_kube_config()  # Load the kubeconfig file to access the cluster

v1 = client.CoreV1Api()  # Create a Kubernetes API client for core resources

@app.middleware("http")
async def require_token(requests: Request, call_next):
    if requests.url.path.startswith("/mcp"):
        auth = requests.headers.get("authorization", "")
        if not secrets.compare_digest(auth, f"Bearer {MCP_TOKEN}"):
            return JSONResponse({"detail": "Unauthorized"}, status_code=401)
    return await call_next(requests)  # Call the next middleware or route handler

# A "route": when someone sends GET /  ...run this function.
# Whatever you return (a dict here) FastAPI turns into JSON automatically.
@app.get("/")
def root():
    return {"service": "k3s-mcp", "status": "learning"}


# A route can take a "path parameter". The {name} in the URL is passed
# into the function, and the type hint (str) tells FastAPI to validate it.
# Try: http://localhost:8000/hello/jayden
@app.get("/hello/{name}")
def hello(name: str):
    return {"message": f"Hello, {name}!"}

@app.get("/healthz")
def healthz():
    return {"ok": True}

@mcp.tool()
def list_nodes() -> list[dict]:
    """List the nodes in my k3s cluster and whether each one is Ready."""
   # nodes = v1.list_node()  
    return [
        {"name": "optiplex-1", "status": "Ready"},
        {"name": "optiplex-2", "status": "Ready"},
        {"name": "optiplex-3", "status": "NotReady"},
    ]


app.mount("/", mcp_app)  # Mount the MCP app at the root path