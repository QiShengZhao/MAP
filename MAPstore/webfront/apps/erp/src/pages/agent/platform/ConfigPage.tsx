import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiClientError,
  Button,
  Card,
  EmptyState,
  Spinner,
  useAuth,
  type Agent,
  type Skill,
  type TenantPolicy,
} from "@shop/shared";

type SubTab = "policy" | "agents" | "skills";

// ── 策略 ──
function PolicySection() {
  const { admin, user } = useAuth();
  const qc = useQueryClient();
  const [text, setText] = useState("");
  const [err, setErr] = useState("");
  const [ok, setOk] = useState(false);

  const { data, isLoading } = useQuery({
    queryKey: ["policy"],
    queryFn: () => user.policy(),
  });

  useEffect(() => {
    if (data) setText(JSON.stringify(data, null, 2));
  }, [data]);

  const save = useMutation({
    mutationFn: (policy: TenantPolicy) => admin.updatePolicy(policy),
    onSuccess: () => {
      setErr("");
      setOk(true);
      qc.invalidateQueries({ queryKey: ["policy"] });
    },
    onError: (e) => setErr(e instanceof ApiClientError ? e.message : "保存失败"),
  });

  function onSave() {
    setErr("");
    setOk(false);
    let parsed: TenantPolicy;
    try {
      parsed = JSON.parse(text) as TenantPolicy;
    } catch {
      setErr("JSON 解析失败，请检查格式。");
      return;
    }
    save.mutate(parsed);
  }

  if (isLoading) return <Spinner />;

  return (
    <Card>
      <h3 className="mb-3 text-sm font-semibold">租户策略（JSON）</h3>
      <textarea
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          setOk(false);
        }}
        className="h-80 w-full resize-none rounded-md border border-border bg-bg px-3 py-2 font-mono text-xs outline-none focus:border-accent"
      />
      {err && <p className="mt-2 text-sm text-err">{err}</p>}
      {ok && <p className="mt-2 text-sm text-ok">已保存。</p>}
      <div className="mt-3 flex justify-end">
        <Button onClick={onSave} disabled={save.isPending}>
          保存
        </Button>
      </div>
    </Card>
  );
}

// ── Agents ──
function AgentsSection() {
  const { admin, user } = useAuth();
  const qc = useQueryClient();
  const [err, setErr] = useState("");
  const [form, setForm] = useState({ name: "", model: "", system_prompt: "" });
  const [editing, setEditing] = useState<Record<string, { model: string; system_prompt: string }>>(
    {},
  );

  const { data, isLoading } = useQuery({
    queryKey: ["agents"],
    queryFn: () => user.listAgents(),
  });

  function invalidate() {
    qc.invalidateQueries({ queryKey: ["agents"] });
  }
  function onErr(e: unknown) {
    setErr(e instanceof ApiClientError ? e.message : "操作失败");
  }

  const create = useMutation({
    mutationFn: () => admin.createAgent(form),
    onSuccess: () => {
      setErr("");
      setForm({ name: "", model: "", system_prompt: "" });
      invalidate();
    },
    onError: onErr,
  });
  const update = useMutation({
    mutationFn: (a: Partial<Agent> & { id: string }) =>
      admin.updateAgent(a.id, { model: a.model, system_prompt: a.system_prompt }),
    onSuccess: () => {
      setErr("");
      invalidate();
    },
    onError: onErr,
  });

  return (
    <div className="space-y-6">
      {err && <p className="text-sm text-err">{err}</p>}

      {isLoading ? (
        <Spinner />
      ) : data?.length ? (
        <div className="space-y-3">
          {data.map((a) => {
            const edit = editing[a.id] ?? {
              model: a.model ?? "",
              system_prompt: a.system_prompt ?? "",
            };
            return (
              <Card key={a.id}>
                <p className="mb-2 font-medium">{a.name}</p>
                <div className="grid gap-2 sm:grid-cols-2">
                  <label className="block">
                    <span className="mb-1 block text-xs text-dim">模型</span>
                    <input
                      value={edit.model}
                      onChange={(e) =>
                        setEditing({ ...editing, [a.id]: { ...edit, model: e.target.value } })
                      }
                      className="w-full rounded-md border border-border bg-bg px-3 py-2 outline-none focus:border-accent"
                    />
                  </label>
                </div>
                <label className="mt-2 block">
                  <span className="mb-1 block text-xs text-dim">系统提示</span>
                  <textarea
                    value={edit.system_prompt}
                    onChange={(e) =>
                      setEditing({
                        ...editing,
                        [a.id]: { ...edit, system_prompt: e.target.value },
                      })
                    }
                    className="h-20 w-full resize-none rounded-md border border-border bg-bg px-3 py-2 text-sm outline-none focus:border-accent"
                  />
                </label>
                <div className="mt-2 flex justify-end">
                  <Button
                    onClick={() =>
                      update.mutate({
                        id: a.id,
                        model: edit.model,
                        system_prompt: edit.system_prompt,
                      })
                    }
                    disabled={update.isPending}
                  >
                    保存
                  </Button>
                </div>
              </Card>
            );
          })}
        </div>
      ) : (
        <EmptyState title="还没有 Agent" hint="用下面的表单创建一个。" />
      )}

      <Card>
        <h3 className="mb-3 text-sm font-semibold">新建 Agent</h3>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="block">
            <span className="mb-1 block text-xs text-dim">名称</span>
            <input
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              className="w-full rounded-md border border-border bg-bg px-3 py-2 outline-none focus:border-accent"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">模型</span>
            <input
              value={form.model}
              onChange={(e) => setForm({ ...form, model: e.target.value })}
              className="w-full rounded-md border border-border bg-bg px-3 py-2 outline-none focus:border-accent"
            />
          </label>
          <label className="block sm:col-span-2">
            <span className="mb-1 block text-xs text-dim">系统提示</span>
            <textarea
              value={form.system_prompt}
              onChange={(e) => setForm({ ...form, system_prompt: e.target.value })}
              className="h-20 w-full resize-none rounded-md border border-border bg-bg px-3 py-2 text-sm outline-none focus:border-accent"
            />
          </label>
        </div>
        <div className="mt-3 flex justify-end">
          <Button onClick={() => create.mutate()} disabled={create.isPending || !form.name.trim()}>
            创建
          </Button>
        </div>
      </Card>
    </div>
  );
}

// ── 技能 ──
function SkillsSection() {
  const { admin, user } = useAuth();
  const qc = useQueryClient();
  const [err, setErr] = useState("");
  const [source, setSource] = useState("");
  const [preview, setPreview] = useState<Skill | null>(null);

  const installed = useQuery({ queryKey: ["skills"], queryFn: () => user.listSkills() });
  const catalog = useQuery({ queryKey: ["skill-catalog"], queryFn: () => user.skillCatalog() });

  function invalidate() {
    qc.invalidateQueries({ queryKey: ["skills"] });
  }
  function onErr(e: unknown) {
    setErr(e instanceof ApiClientError ? e.message : "操作失败");
  }

  const previewM = useMutation({
    mutationFn: (s: string) => admin.importSkillPreview(s),
    onSuccess: (res) => {
      setErr("");
      setPreview(res);
    },
    onError: (e) => {
      setPreview(null);
      onErr(e);
    },
  });
  const importM = useMutation({
    mutationFn: (s: string) => admin.importSkill(s),
    onSuccess: () => {
      setErr("");
      setSource("");
      setPreview(null);
      invalidate();
    },
    onError: onErr,
  });
  const remove = useMutation({
    mutationFn: (id: string) => admin.deleteSkill(id),
    onSuccess: () => {
      setErr("");
      invalidate();
    },
    onError: onErr,
  });

  return (
    <div className="space-y-6">
      {err && <p className="text-sm text-err">{err}</p>}

      <div>
        <h3 className="mb-2 text-sm font-semibold">已安装技能</h3>
        {installed.isLoading ? (
          <Spinner />
        ) : installed.data?.length ? (
          <div className="overflow-hidden rounded-lg border border-border">
            <table className="w-full text-sm">
              <thead className="bg-panel text-dim">
                <tr>
                  <th className="px-4 py-3 text-left">名称</th>
                  <th className="px-4 py-3 text-left">描述</th>
                  <th className="px-4 py-3 text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {installed.data.map((s) => (
                  <tr key={s.id} className="border-t border-border">
                    <td className="px-4 py-3">{s.name}</td>
                    <td className="px-4 py-3 text-dim">{s.description ?? "—"}</td>
                    <td className="px-4 py-3 text-right">
                      <span className="row-actions">
                      <Button
                        variant="danger"
                        className="px-2 py-1 text-xs"
                        onClick={() => remove.mutate(s.id)}
                        disabled={remove.isPending}
                      >
                        删除
                      </Button>
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState title="还没有安装技能" />
        )}
      </div>

      <Card>
        <h3 className="mb-3 text-sm font-semibold">导入技能</h3>
        <label className="mb-3 block">
          <span className="mb-1 block text-xs text-dim">来源（URL 或 ID）</span>
          <input
            value={source}
            onChange={(e) => setSource(e.target.value)}
            placeholder="https://… 或 skill-id"
            className="w-full rounded-md border border-border bg-bg px-3 py-2 outline-none focus:border-accent"
          />
        </label>
        <div className="flex gap-3">
          <Button
            variant="ghost"
            onClick={() => previewM.mutate(source.trim())}
            disabled={previewM.isPending || !source.trim()}
          >
            预览
          </Button>
          <Button
            onClick={() => importM.mutate(source.trim())}
            disabled={importM.isPending || !source.trim()}
          >
            导入
          </Button>
        </div>
        {preview && (
          <div className="mt-3 rounded-md border border-border bg-bg p-3 text-sm">
            <p className="font-medium">{preview.name}</p>
            {preview.description && <p className="mt-1 text-dim">{preview.description}</p>}
          </div>
        )}
      </Card>

      <div>
        <h3 className="mb-2 text-sm font-semibold">技能目录</h3>
        {catalog.isLoading ? (
          <Spinner />
        ) : catalog.data?.length ? (
          <div className="overflow-hidden rounded-lg border border-border">
            <table className="w-full text-sm">
              <thead className="bg-panel text-dim">
                <tr>
                  <th className="px-4 py-3 text-left">名称</th>
                  <th className="px-4 py-3 text-left">描述</th>
                  <th className="px-4 py-3 text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {catalog.data.map((s) => (
                  <tr key={s.id} className="border-t border-border">
                    <td className="px-4 py-3">{s.name}</td>
                    <td className="px-4 py-3 text-dim">{s.description ?? "—"}</td>
                    <td className="px-4 py-3 text-right">
                      <span className="row-actions">
                      <Button
                        variant="ghost"
                        className="px-2 py-1 text-xs"
                        onClick={() => importM.mutate(s.source ?? s.id)}
                        disabled={importM.isPending}
                      >
                        导入
                      </Button>
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="text-sm text-dim">目录为空。</p>
        )}
      </div>
    </div>
  );
}

export function ConfigPage() {
  const [tab, setTab] = useState<SubTab>("policy");
  const tabs: Array<{ id: SubTab; label: string }> = [
    { id: "policy", label: "策略" },
    { id: "agents", label: "Agents" },
    { id: "skills", label: "技能" },
  ];

  return (
    <div className="mx-auto max-w-4xl overflow-y-auto p-6">
      <h2 className="mb-4 text-lg font-semibold">配置</h2>
      <div className="mb-4 flex gap-1">
        {tabs.map((t) => (
          <button
            key={t.id}
            onClick={() => setTab(t.id)}
            className={`rounded-md px-3 py-1.5 text-sm ${
              tab === t.id ? "bg-surface text-accent" : "text-dim hover:bg-surface hover:text-text"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {tab === "policy" && <PolicySection />}
      {tab === "agents" && <AgentsSection />}
      {tab === "skills" && <SkillsSection />}
    </div>
  );
}
