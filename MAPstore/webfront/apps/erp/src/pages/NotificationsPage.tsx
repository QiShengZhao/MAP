import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi } from "../api";
import { Card, PageHeader, inputCls, useToast } from "../components/ui";

export function NotificationsPage() {
  const { api } = useAuth();
  const toast = useToast();
  const [userId, setUserId] = useState("");
  const [channel, setChannel] = useState("line");
  const [body, setBody] = useState("通知内容");
  const provider = useMutation({
    mutationFn: () => erpApi(api).notificationProvider({
      code: `${channel}-main`, channel, display_name: channel,
      enabled: true, config: {}, secret: "",
    }),
    onSuccess: () => toast.ok("通知 provider 已注册"),
    onError: (error: any) => toast.err(error?.message ?? "注册失败"),
  });
  const preference = useMutation({
    mutationFn: () => erpApi(api).notificationPreference({
      user_id: userId, channel, enabled: true,
    }),
    onSuccess: () => toast.ok("偏好已更新"),
    onError: (error: any) => toast.err(error?.message ?? "更新失败"),
  });
  const enqueue = useMutation({
    mutationFn: () => erpApi(api).enqueueNotification({
      user_id: userId, channel, body,
    }),
    onSuccess: () => toast.ok("通知已入队"),
    onError: (error: any) => toast.err(error?.message ?? "发送失败"),
  });
  return (
    <div className="space-y-4">
      <PageHeader title="通知中心" desc="LINE / KakaoTalk / WhatsApp 通道配置与发送。" />
      <Card title="通知配置">
        <div className="grid gap-3 md:grid-cols-3">
          <input className={inputCls} value={userId} onChange={(e) => setUserId(e.target.value)} placeholder="用户 ID" />
          <input className={inputCls} value={channel} onChange={(e) => setChannel(e.target.value)} placeholder="通道" />
          <input className={inputCls} value={body} onChange={(e) => setBody(e.target.value)} placeholder="内容" />
        </div>
        <div className="mt-3 flex flex-wrap gap-2">
          <Button disabled={provider.isPending} onClick={() => provider.mutate()}>注册 Provider</Button>
          <Button disabled={preference.isPending} onClick={() => preference.mutate()}>更新偏好</Button>
          <Button disabled={enqueue.isPending} onClick={() => enqueue.mutate()}>发送通知</Button>
        </div>
      </Card>
    </div>
  );
}
