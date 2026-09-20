import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiClientError,
  Button,
  Card,
  EmptyState,
  Spinner,
  useAuth,
  type McpServerDef,
} from "@thor/shared";

interface FormState {
  name: string;
  url: string;
  headers: string;
  timeout_seconds: number;
  enabled: boolean;
}

const EMPTY_FORM: FormState = {
  name: "",
  url: "",
  headers: "{}",
  timeout_seconds: 30,
  enabled: true,
};

function parseHeaders(text: string): Record<string, string> {
  const raw = JSON.parse(text || "{}") as Record<string, unknown>;
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(raw)) out[k] = String(v);
  return out;
}

/** MCP Server 配置：agent 通过 MCP 调用业务系统工具（如 ERP）。 */
export function McpPage() {
  const { admin } = useAuth();
  const qc = useQueryClient();
  const [err, setErr] = useState("");
  const [form, setForm] = useState<FormState>(EMPTY_FORM);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [testing, setTesting] = useState<McpServerDef | null>(null);
  const [testResult, setTestResult] = useState<{
    ok: boolean;
    tools: { name: string; description: string }[];
    message?: string;
  } | null>(null);

  const { data, isLoading } = useQuery({
    queryKey: ["mcp-servers"],
    queryFn: () => admin.listMcpServers(),
  });

  function invalidate() {
    qc.invalidateQueries({ queryKey: ["mcp-servers"] });
  }
  function onErr(e: unknown) {
    setErr(e instanceof ApiClientError ? e.message : "操作失败");
  }

  const save = useMutation<{ ok: boolean } | { id: string }, unknown, void>({
    mutationFn: () => {
      const body = {
        name: form.name.trim(),
        url: form.url.trim(),
        headers: parseHeaders(form.headers),
        timeout_seconds: form.timeout_seconds,
        enabled: form.enabled,
      };
      return editingId
        ? admin.updateMcpServer(editingId, body)
        : admin.createMcpServer(body);
    },
    onSuccess: () => {
      setErr("");
      setForm(EMPTY_FORM);
      setEditingId(null);
      invalidate();
    },
    onError: onErr,
  });

  const remove = useMutation({
    mutationFn: (id: string) => admin.deleteMcpServer(id),
    onSuccess: () => {
      setErr("");
      invalidate();
    },
    onError: onErr,
  });

  const test = useMutation({
    mutationFn: (s: McpServerDef) => admin.testMcpServer(s.id),
    onSuccess: (res) => {
      setErr("");
      setTestResult({ ok: true, tools: res.tools });
    },
    onError: (e: unknown) => {
      setTestResult({
        ok: false,
        tools: [],
        message: e instanceof ApiClientError ? e.message : "连接失败",
      });
    },
  });

  function startEdit(s: McpServerDef) {
    setEditingId(s.id);
    setForm({
      name: s.name,
      url: s.url,
      headers: JSON.stringify(s.headers ?? {}, null, 2),
      timeout_seconds: s.timeout_seconds ?? 30,
      enabled: s.enabled,
    });
  }

  return (
    <div className="mx-auto max-w-4xl overflow-y-auto p-6">
      <div className="mb-4">
        <h2 className="text-lg font-semibold">MCP Server 配置</h2>
        <p className="text-sm text-dim">
          业务系统（如 ERP）通过 MCP 接入后，agent 即可在编排中调用
          mcp.&lt;server&gt;.&lt;tool&gt; 工具处理业务。
        </p>
      </div>

      {err && <p className="mb-3 text-sm text-err">{err}</p>}

      {isLoading ? (
        <Spinner />
      ) : data?.length ? (
        <div className="space-y-3">
          {data.map((s) => (
            <Card key={s.id} className="flex items-center gap-4">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="font-medium">{s.name}</span>
                  <span
                    className={`rounded-full px-2 py-0.5 text-[11px] ${
                      s.enabled
                        ? "bg-ok/15 text-ok"
                        : "border border-border text-dim"
                    }`}
                  >
                    {s.enabled ? "已启用" : "已停用"}
                  </span>
                </div>
                <p className="mt-0.5 truncate text-sm text-dim">{s.url}</p>
              </div>
              <div className="flex shrink-0 items-center gap-2">
                <Button
                  variant="ghost"
                  className="px-2 py-1 text-xs"
                  onClick={() => {
                    setTesting(s);
                    setTestResult(null);
                    test.mutate(s);
                  }}
                  disabled={test.isPending}
                >
                  测试
                </Button>
                <Button
                  variant="ghost"
                  className="px-2 py-1 text-xs"
                  onClick={() => startEdit(s)}
                >
                  编辑
                </Button>
                <Button
                  variant="danger"
                  className="px-2 py-1 text-xs"
                  onClick={() => remove.mutate(s.id)}
                  disabled={remove.isPending}
                >
                  删除
                </Button>
              </div>
            </Card>
          ))}
        </div>
      ) : (
        <EmptyState
          title="还没有 MCP Server"
          hint="添加业务系统 MCP 地址，agent 即可在编排中调用它的工具。"
        />
      )}

      {testing && (
        <div className="fixed inset-0 z-40 animate-fade-in bg-black/40" onClick={() => setTesting(null)}>
          <div className="absolute inset-y-0 right-0 flex max-h-full w-full animate-slide-in-right flex-col rounded-l-[20px] border border-border/60 bg-white/85 shadow-2xl backdrop-blur-2xl max-w-lg" onClick={(e) => e.stopPropagation()}>
            <header className="flex shrink-0 items-center justify-between px-6 py-4">
              <h3 className="text-sm font-semibold">测试：{testing.name}</h3>
              <button onClick={() => setTesting(null)} className="flex h-7 w-7 items-center justify-center rounded-full text-dim transition-colors hover:bg-surface hover:text-text" title="关闭">✕</button>
            </header>
            <div className="flex-1 overflow-y-auto px-6 pb-6">
              <p className="mb-3 truncate text-xs text-dim">{testing.url}</p>
              {test.isPending ? (
                <Spinner />
              ) : testResult ? (
                testResult.ok ? (
                  <div>
                    <p className="mb-2 text-sm text-ok">连接成功，工具列表：</p>
                    <ul className="space-y-1 text-xs">
                      {testResult.tools.map((t) => (
                        <li key={t.name} className="rounded border border-border p-2">
                          <code className="text-accent">{t.name}</code>
                          {t.description && (
                            <p className="mt-0.5 text-dim">{t.description}</p>
                          )}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : (
                  <p className="text-sm text-err">
                    连接失败：{testResult.message ?? "未知错误"}
                  </p>
                )
              ) : null}
              <div className="mt-3 flex justify-end">
                <Button variant="ghost" onClick={() => setTesting(null)}>
                  关闭
                </Button>
              </div>
            </div>
          </div>
        </div>
      )}

      <Card className="mt-6">
        <h3 className="mb-3 text-sm font-semibold">
          {editingId ? "编辑 MCP Server" : "添加 MCP Server"}
        </h3>
        <div className="grid gap-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block">
              <span className="mb-1 block text-xs text-dim">名称</span>
              <input
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                placeholder="如：erp-mcp"
                className="w-full rounded-md border border-border bg-bg px-3 py-2 outline-none focus:border-accent"
              />
            </label>
            <label className="block">
              <span className="mb-1 block text-xs text-dim">超时（秒）</span>
              <input
                type="number"
                value={form.timeout_seconds}
                onChange={(e) =>
                  setForm({
                    ...form,
                    timeout_seconds: Number(e.target.value) || 30,
                  })
                }
                className="w-full rounded-md border border-border bg-bg px-3 py-2 outline-none focus:border-accent"
              />
            </label>
          </div>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">
              URL（MCP Streamable HTTP 端点）
            </span>
            <input
              value={form.url}
              onChange={(e) => setForm({ ...form, url: e.target.value })}
              placeholder="https://erp.example.com/mcp"
              className="w-full rounded-md border border-border bg-bg px-3 py-2 outline-none focus:border-accent"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">
              请求头（JSON，如认证令牌）
            </span>
            <textarea
              value={form.headers}
              onChange={(e) => setForm({ ...form, headers: e.target.value })}
              rows={3}
              className="w-full resize-none rounded-md border border-border bg-bg px-3 py-2 font-mono text-xs outline-none focus:border-accent"
            />
          </label>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={form.enabled}
              onChange={(e) => setForm({ ...form, enabled: e.target.checked })}
              className="accent-[var(--accent)]"
            />
            启用
          </label>
        </div>
        <div className="mt-3 flex justify-end gap-2">
          {editingId && (
            <Button
              variant="ghost"
              onClick={() => {
                setEditingId(null);
                setForm(EMPTY_FORM);
              }}
            >
              取消编辑
            </Button>
          )}
          <Button
            onClick={() => save.mutate()}
            disabled={save.isPending || !form.name.trim() || !form.url.trim()}
          >
            {editingId ? "保存" : "添加"}
          </Button>
        </div>
      </Card>
    </div>
  );
}
