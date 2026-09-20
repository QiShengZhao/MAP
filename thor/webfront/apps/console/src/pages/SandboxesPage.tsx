import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import {
  ApiClientError,
  Button,
  Card,
  EmptyState,
  Spinner,
  useAuth,
} from "@thor/shared";

interface ExecResult {
  stdout: string;
  stderr: string;
  exit_code: number;
}

function ExecPanel({ sessionId, onClose }: { sessionId: string; onClose: () => void }) {
  const { admin } = useAuth();
  const [cmd, setCmd] = useState("");
  const [err, setErr] = useState("");
  const [result, setResult] = useState<ExecResult | null>(null);

  const exec = useMutation({
    mutationFn: (c: string) => admin.execSandbox(sessionId, c),
    onSuccess: (res) => {
      setErr("");
      setResult(res);
    },
    onError: (e) => {
      setResult(null);
      setErr(e instanceof ApiClientError ? e.message : "执行失败");
    },
  });

  return (
    <Card className="mt-4">
      <div className="mb-3 flex items-center justify-between">
        <h3 className="text-sm font-semibold">
          执行命令 · <span className="font-mono text-xs text-dim">{sessionId.slice(0, 8)}</span>
        </h3>
        <button onClick={onClose} className="text-dim hover:text-text" title="关闭">
          ✕
        </button>
      </div>
      <textarea
        value={cmd}
        onChange={(e) => setCmd(e.target.value)}
        placeholder="要在沙箱内执行的命令…"
        className="h-20 w-full resize-none rounded-md border border-border bg-bg px-3 py-2 font-mono text-xs outline-none focus:border-accent"
      />
      <div className="mt-2 flex justify-end">
        <Button onClick={() => exec.mutate(cmd)} disabled={exec.isPending || !cmd.trim()}>
          执行
        </Button>
      </div>
      {err && <p className="mt-2 text-sm text-err">{err}</p>}
      {result && (
        <div className="mt-3 space-y-2 text-xs">
          <p className="text-dim">
            退出码：<span className={result.exit_code === 0 ? "text-ok" : "text-err"}>{result.exit_code}</span>
          </p>
          {result.stdout && (
            <div>
              <p className="mb-1 text-dim">stdout</p>
              <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded-md border border-border bg-bg p-2">
                {result.stdout}
              </pre>
            </div>
          )}
          {result.stderr && (
            <div>
              <p className="mb-1 text-dim">stderr</p>
              <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded-md border border-border bg-bg p-2 text-err">
                {result.stderr}
              </pre>
            </div>
          )}
        </div>
      )}
    </Card>
  );
}

export function SandboxesPage() {
  const { admin } = useAuth();
  const [selected, setSelected] = useState<string | null>(null);

  const { data, isLoading } = useQuery({
    queryKey: ["sandboxes"],
    queryFn: () => admin.listSandboxes(),
  });

  return (
    <div className="mx-auto max-w-5xl overflow-y-auto p-6">
      <h2 className="mb-4 text-lg font-semibold">沙箱</h2>

      {isLoading ? (
        <div className="flex justify-center py-10">
          <Spinner />
        </div>
      ) : data?.length ? (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead className="bg-panel text-dim">
              <tr>
                <th className="px-4 py-3 text-left">会话 ID</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-left">镜像</th>
                <th className="px-4 py-3 text-left">创建时间</th>
                <th className="px-4 py-3 text-right">操作</th>
              </tr>
            </thead>
            <tbody>
              {data.map((s) => (
                <tr key={s.session_id} className="border-t border-border">
                  <td className="px-4 py-3 font-mono text-xs">{s.session_id.slice(0, 8)}</td>
                  <td className="px-4 py-3">{s.status}</td>
                  <td className="px-4 py-3 text-dim">{s.image ?? "—"}</td>
                  <td className="px-4 py-3 text-dim">{s.created_at ?? "—"}</td>
                  <td className="px-4 py-3 text-right">
                    <span className="row-actions">
                      <Button
                        variant="ghost"
                        className="px-2 py-1 text-xs"
                        onClick={() =>
                          setSelected(selected === s.session_id ? null : s.session_id)
                        }
                      >
                        执行
                      </Button>
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState title="没有运行中的沙箱" />
      )}

      {selected && <ExecPanel sessionId={selected} onClose={() => setSelected(null)} />}
    </div>
  );
}
