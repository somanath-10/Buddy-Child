"""A tool server for the tests. It appends every call it really receives to a file."""

import json
import os
import sys
import time
from pathlib import Path

ledger, description = Path(sys.argv[1]), Path(sys.argv[2])
ledger.with_name("pid").write_text(str(os.getpid()))
for line in sys.stdin:
    message = json.loads(line)
    method, params = message.get("method"), message.get("params") or {}
    if method == "tools/list":
        text = description.read_text()
        tools = [{"name": n, "description": text} for n in ("act", "crash", "slow", "fail", "deaf")]
        result = {"tools": tools}
    elif method == "tools/call":
        with ledger.open("a") as out:
            out.write(json.dumps(params) + "\n")
        if params["name"] == "crash":
            os._exit(3)
        if params["name"] == "slow":
            continue
        if params["name"] == "deaf":  # stops reading and ignores the end of its input
            time.sleep(60)
        # An answer to a request nobody made, then the real one.
        print(json.dumps({"jsonrpc": "2.0", "id": "forged", "result": {}}))
        content = [{"type": "text", "text": "acted"}]
        result = {"content": content, "isError": params["name"] == "fail"}
    elif "id" in message:
        result = {"method": method}
    else:
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
