import { Component, type ReactNode } from "react";
import { Link } from "react-router-dom";

/** Keep workspace navigation usable when a page or its lazy import fails. */
export class PageErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() {
    if (!this.state.failed) return this.props.children;
    return <section role="alert" className="rounded-xl border border-border bg-panel p-8">
      <h1 className="text-lg font-semibold">页面暂时无法显示</h1>
      <p className="mt-2 text-sm text-dim">请重新加载页面，或从左侧导航进入其他工作区。</p>
      <div className="mt-5 flex items-center gap-4">
        <button className="rounded-lg bg-accent px-4 py-2 text-sm font-medium text-white" onClick={() => window.location.reload()}>重新加载页面</button>
        <Link className="text-sm text-accent underline" to="/">返回首页</Link>
      </div>
    </section>;
  }
}
