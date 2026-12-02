/** ApiClient against a tiny local HTTP server (no python needed). */
import * as assert from "assert";
import * as http from "http";
import { AddressInfo } from "net";
import { ApiClient, ApiError } from "../../src/api";

suite("ApiClient", () => {
  let srv: http.Server;
  let api: ApiClient;
  const seen: { method?: string; url?: string; body: string }[] = [];

  suiteSetup(async () => {
    srv = http.createServer((req, res) => {
      let body = "";
      req.on("data", (c) => (body += c));
      req.on("end", () => {
        seen.push({ method: req.method, url: req.url, body });
        if (req.url === "/api/state") return res.end(JSON.stringify({ version: 7, live: { status: "off" } }));
        if (req.url?.startsWith("/api/cite")) {
          res.statusCode = 409;
          return res.end(JSON.stringify({ detail: "no sentence end" }));
        }
        res.end(JSON.stringify({ ok: true }));
      });
    });
    await new Promise<void>((r) => srv.listen(0, "127.0.0.1", r));
    api = new ApiClient(`http://127.0.0.1:${(srv.address() as AddressInfo).port}`);
  });
  suiteTeardown(() => srv.close());

  test("GET state", async () => {
    assert.strictEqual((await api.state()).version, 7);
  });

  test("POST sends JSON and URL-encodes names", async () => {
    await api.setStatus(3, "rejected");
    assert.deepStrictEqual(JSON.parse(seen[seen.length - 1].body), { status: "rejected" });
    await api.data("02 x.tex");
    assert.strictEqual(seen[seen.length - 1].url, "/api/data?name=02%20x.tex");
  });

  test("HTTP errors become ApiError with the server's detail", async () => {
    await assert.rejects(api.cite({ name: "a.tex", text: "", keys: ["k"] }),
      (e: unknown) => e instanceof ApiError && e.status === 409 && /no sentence end/.test(e.message));
  });

  test("no baseUrl -> clear error", async () => {
    await assert.rejects(new ApiClient("").state(), /not running/);
  });
});
