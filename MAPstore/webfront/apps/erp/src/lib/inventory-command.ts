import { useRef } from "react";

// Keep the same receipt key after an uncertain response; changing the form
// creates a new command. The ref also closes the pre-render double-click gap.
export function useInventoryCommand() {
  const state = useRef({ payload: "", id: "", busy: false });
  return {
    async run(body: Record<string, unknown>, send: (request: Record<string, unknown>) => Promise<unknown>) {
      if (state.current.busy) throw new Error("操作正在提交，请稍候");
      const payload = JSON.stringify(body);
      if (state.current.payload !== payload) state.current = { payload, id: crypto.randomUUID(), busy: false };
      state.current.busy = true;
      try {
        const result = await send({ ...body, operation_id: state.current.id });
        state.current.payload = "";
        return result;
      } finally { state.current.busy = false; }
    },
  };
}
