import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import { Container, EmptyState, SectionTitle, Spinner } from "@/components/ui";
import { shopApi } from "@/api/client";
import { money } from "@/lib/format";

type FulfillmentSummary = {
  status: string;
  shipment_count: number;
  delivered_shipment_count: number;
  active_shipment_count: number;
};

type TransactionOrder = Awaited<ReturnType<typeof shopApi.getOrder>> & {
  fulfillment_summary?: FulfillmentSummary;
};

const PAYMENT_CONFIRMED = new Set([
  "paid", "partially_shipped", "shipped", "delivered", "partially_refunded", "refunded",
]);

function PaymentFact({ order }: { order: TransactionOrder }) {
  const confirmed = PAYMENT_CONFIRMED.has(order.status);
  return (
    <section className="rounded-2xl border border-line bg-white p-5" aria-labelledby="payment-fact-title">
      <h2 id="payment-fact-title" className="font-sans text-lg font-semibold text-ink">Payment</h2>
      <p className="mt-2 text-sm text-ink-dim">
        {confirmed
          ? "Payment is confirmed by the order service."
          : "Payment is awaiting provider confirmation. A checkout redirect is not proof of payment."}
      </p>
      <p className="mt-3 font-semibold text-ink">{money(order.total_cents, order.currency)}</p>
      {(order.refunded_cents ?? 0) > 0 && <p className="mt-1 text-sm text-ink-dim">Refunded: {money(order.refunded_cents ?? 0, order.currency)}</p>}
    </section>
  );
}

function FulfillmentFact({ order }: { order: TransactionOrder }) {
  const summary = order.fulfillment_summary;
  return (
    <section className="rounded-2xl border border-line bg-white p-5" aria-labelledby="fulfillment-fact-title">
      <h2 id="fulfillment-fact-title" className="font-sans text-lg font-semibold text-ink">Fulfillment</h2>
      <p className="mt-2 text-sm capitalize text-ink-dim">{summary?.status?.split("_").join(" ") ?? "Preparing"}</p>
      {summary && <p className="mt-1 text-sm text-ink-dim">{summary.delivered_shipment_count} of {summary.shipment_count} packages delivered</p>}
      <div className="mt-4 space-y-3">
        {(order.shipments ?? []).map((shipment) => (
          <div key={shipment.id} className="rounded-xl bg-action-50 p-3 text-sm">
            <p className="font-medium text-ink">{shipment.carrier || "Carrier pending"} {shipment.tracking_no}</p>
            <p className="mt-1 capitalize text-ink-dim">{shipment.status.split("_").join(" ")}</p>
            {shipment.events[0] && <p className="mt-1 text-ink-dim">{shipment.events[0].description || shipment.events[0].location}</p>}
          </div>
        ))}
      </div>
    </section>
  );
}

export function TransactionOrdersPage() {
  const orders = useQuery({ queryKey: ["transaction-orders"], queryFn: shopApi.getOrders });
  return (
    <Container className="py-8">
      <SectionTitle title="Orders and transactions" sub="Payment facts, packages, and after-sales status." />
      {orders.isLoading && <Spinner />}
      {orders.isError && <EmptyState title="Orders could not be loaded" hint="Please retry from your account." />}
      {orders.data?.orders.length === 0 && <EmptyState title="No orders yet" hint="Your completed orders will appear here." />}
      <div className="space-y-3">
        {orders.data?.orders.map((order) => (
          <Link key={order.id} to={`/transactions/${order.id}`} className="block rounded-2xl border border-line bg-white p-5 hover:border-action-400">
            <div className="flex items-center justify-between gap-3"><span className="font-semibold text-ink">{order.order_no}</span><span className="text-sm capitalize text-ink-dim">{order.status.split("_").join(" ")}</span></div>
            <p className="mt-2 text-sm text-ink-dim">{money(order.total_cents, order.currency)}</p>
          </Link>
        ))}
      </div>
    </Container>
  );
}

export function TransactionDetailPage() {
  const { orderId = "" } = useParams();
  const order = useQuery({ queryKey: ["transaction-order", orderId], queryFn: () => shopApi.getOrder(orderId), enabled: Boolean(orderId) });
  if (order.isLoading) return <Container className="py-16"><Spinner /></Container>;
  if (order.isError || !order.data) return <Container className="py-16"><EmptyState title="Order could not be loaded" hint="Check that you are signed in with the purchasing account." /></Container>;
  const detail = order.data as TransactionOrder;
  return (
    <Container className="py-8">
      <SectionTitle title={detail.order_no} sub="Order facts are shown from the Order service." action={<Link className="btn-outline" to={`/after-sales?order=${encodeURIComponent(detail.id)}`}>After-sales</Link>} />
      <div className="grid gap-5 lg:grid-cols-2"><PaymentFact order={detail} /><FulfillmentFact order={detail} /></div>
    </Container>
  );
}

export function AfterSalesPage() {
  const returns = useQuery({ queryKey: ["after-sales-returns"], queryFn: shopApi.getReturns });
  return (
    <Container className="py-8">
      <SectionTitle title="After-sales" sub="Return progress reflects buyer, merchant, and warehouse updates." />
      {returns.isLoading && <Spinner />}
      {returns.isError && <EmptyState title="After-sales cases could not be loaded" hint="Please retry from your account." />}
      {returns.data?.returns.length === 0 && <EmptyState title="No return cases" hint="Eligible orders can be opened from their order detail." />}
      <div className="space-y-3">
        {returns.data?.returns.map((rma) => (
          <article key={rma.id} className="rounded-2xl border border-line bg-white p-5">
            <div className="flex items-center justify-between gap-3"><h2 className="font-semibold text-ink">{rma.rma_no}</h2><span className="text-sm capitalize text-ink-dim">{rma.status}</span></div>
            <p className="mt-2 text-sm text-ink-dim">{rma.reason || "No reason supplied"}</p>
            {rma.tracking_no && <p className="mt-2 text-sm text-ink-dim">Return tracking: {rma.carrier} {rma.tracking_no}</p>}
          </article>
        ))}
      </div>
    </Container>
  );
}
