import { ApiClientError, Button } from "@thor/shared";

export function QueryError({ error, onRetry, label = "数据加载失败" }: {
  error: unknown;
  onRetry: () => void;
  label?: string;
}) {
  const detail = error instanceof ApiClientError ? error.message : "服务暂时不可用";
  return (
    <div role="alert" className="rounded-lg border border-err/30 bg-err/5 p-4 text-sm">
      <p className="font-medium text-err">{label}</p>
      <p className="mt-1 text-dim">{detail}</p>
      <Button className="mt-3" variant="ghost" onClick={onRetry}>重新加载</Button>
    </div>
  );
}
