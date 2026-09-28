/* Isolated local-only reverse proxy for Playwright preview acceptance. */
const http = require("node:http");

const port = Number(process.env.STOREFRONT_PREVIEW_PROXY_PORT ?? 5176);

http.createServer((request, response) => {
  const targetPort = request.url?.startsWith("/store/") ? 8000 : 5175;
  const upstream = http.request({
    hostname: "127.0.0.1",
    port: targetPort,
    path: request.url,
    method: request.method,
    headers: { ...request.headers, host: `127.0.0.1:${targetPort}` },
  }, (upstreamResponse) => {
    response.writeHead(upstreamResponse.statusCode ?? 502, upstreamResponse.headers);
    upstreamResponse.pipe(response);
  });
  upstream.on("error", (error) => {
    response.writeHead(502, { "content-type": "text/plain; charset=utf-8" });
    response.end(`Local storefront preview proxy error: ${error.message}`);
  });
  request.pipe(upstream);
}).listen(port, "127.0.0.1", () => console.log(`READY PREVIEW_PROXY=http://127.0.0.1:${port}`));
