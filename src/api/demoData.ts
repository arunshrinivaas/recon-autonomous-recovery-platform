import type {
  OverviewResponse,
  RecoveryActivityRecord,
  TransactionRecord,
} from "@/types/recon";

export const DEMO_TRANSACTIONS: TransactionRecord[] = [
  {
    id: "txn_01j9k8m2",
    transaction_reference: "TXN-2026-88412",
    amount: 131135.15,
    currency: "INR",
    payment_status: "Captured",
    order_status: "Missing",
    issue_type: "Captured payment without order record",
    detection_time: "2026-12-18T11:42:10Z",
    incident_status: "awaiting_approval",
    verification_summary: {
      payment_provider_verification: {
        status: "verified",
        detail: "IndiPay-SIM UPI charge pay_ind_88412 captured (₹1,31,135.15 INR).",
      },
      order_database_verification: {
        status: "mismatch",
        detail: "No order record found for checkout_session cs_sim_a19f82c in orders_db.",
      },
      duplicate_transaction_check: {
        status: "verified",
        detail: "Zero duplicate charges or prior recovery attempts detected.",
      },
      amount_currency_matching: {
        status: "verified",
        detail: "Cart total (₹1,31,135.15 INR) matches provider capture amount.",
      },
      settlement_status: {
        status: "pending",
        detail: "Included in pending NPCI/SuryaBank-SIM settlement batch po_99210.",
      },
    },
    investigation_findings: {
      discovered:
        "Payment webhook payment_intent.succeeded arrived at 11:40:02Z, but order creation timed out after 5,000ms due to an inventory lock contention on SKU-IND-002.",
      evidence_sources: [
        "IndiPay-SIM Events API (evt_ind_88412)",
        "Commerce Order Ledger (checkout_session cs_sim_a19f82c)",
        "Inventory Lock Audit Log (node-ap-south-01)",
      ],
      root_cause_hypothesis:
        "Transient database lock timeout during order persistence prevented order creation after UPI capture.",
      confidence_strength: "HIGH",
      business_impact:
        "Customer debited ₹1,31,135.15 INR with no fulfillment order or confirmation issued.",
    },
    recovery_recommendation: {
      proposed_operation: "Create missing order record and bind payment intent",
      reason:
        "Payment is captured and inventory is available (14 units in WH-BLR-01). Creating the order restores fulfillment without double-charging.",
      expected_result:
        "Order ORD-2026-88412 created in Paid state; fulfillment event emitted to warehouse queue.",
      risk: "Low — idempotency key prevents duplicate order creation.",
      preconditions: [
        "Payment intent status remains succeeded",
        "No existing order bound to cs_sim_a19f82c",
        "SKU-IND-002 available stock >= 1",
      ],
      idempotency_reference: "rec_idem_88412_v1",
    },
    execution_report: null,
  },
  {
    id: "txn_01j9k7p9",
    transaction_reference: "TXN-2026-88397",
    amount: 45259.9,
    currency: "INR",
    payment_status: "Captured (2x)",
    order_status: "Paid",
    issue_type: "Duplicate payment capture",
    detection_time: "2026-12-18T10:18:45Z",
    incident_status: "requires_attention",
    verification_summary: {
      payment_provider_verification: {
        status: "mismatch",
        detail: "Two captures (₹45,259.90 INR each) recorded 4 seconds apart on BharatGate-SIM.",
      },
      order_database_verification: {
        status: "verified",
        detail: "Order ORD-2026-88397 exists and is marked Paid once.",
      },
      duplicate_transaction_check: {
        status: "mismatch",
        detail: "Second capture psp_ref_991042B has no corresponding order ledger entry.",
      },
      amount_currency_matching: {
        status: "verified",
        detail: "Single order total is ₹45,259.90 INR; excess capture is ₹45,259.90 INR.",
      },
      settlement_status: {
        status: "verified",
        detail: "Both captures authorized; second capture eligible for immediate refund.",
      },
    },
    investigation_findings: {
      discovered:
        "Client retry after gateway 504 timeout submitted a second capture request without the original idempotency key.",
      evidence_sources: [
        "BharatGate-SIM Settlement Report (batch_20261218)",
        "API Gateway Access Logs (req_88397_a, req_88397_b)",
        "Order Ledger (ORD-2026-88397)",
      ],
      root_cause_hypothesis:
        "Missing idempotency header on client-side 3DS fallback retry.",
      confidence_strength: "HIGH",
      business_impact:
        "Customer overcharged ₹45,259.90 INR; high chargeback risk if not refunded.",
    },
    recovery_recommendation: {
      proposed_operation: "Issue full refund on duplicate capture psp_ref_991042B",
      reason:
        "Order ORD-2026-88397 is already fulfilled by the primary capture psp_ref_991041A.",
      expected_result:
        "₹45,259.90 INR refunded to customer; order remains Paid and undisturbed.",
      risk: "Low — targeted to secondary PSP reference only.",
      preconditions: [
        "Primary capture psp_ref_991041A remains settled",
        "Refund not already initiated on psp_ref_991042B",
      ],
      idempotency_reference: "rec_idem_88397_v1",
    },
    execution_report: null,
  },
  {
    id: "txn_01j9k4w1",
    transaction_reference: "TXN-2026-88340",
    amount: 11543.59,
    currency: "INR",
    payment_status: "Captured",
    order_status: "Recovered",
    issue_type: "Webhook delivery failure",
    detection_time: "2026-12-18T08:05:12Z",
    incident_status: "awaiting_verification",
    verification_summary: {
      payment_provider_verification: {
        status: "verified",
        detail: "IndiPay-SIM charge pay_ind_0091 captured (₹11,543.59 INR).",
      },
      order_database_verification: {
        status: "verified",
        detail: "Order ORD-2026-88340 reconciled to Paid status.",
      },
      duplicate_transaction_check: {
        status: "verified",
        detail: "Single payment and single order confirmed.",
      },
      amount_currency_matching: {
        status: "verified",
        detail: "₹11,543.59 INR matched across provider and ledger.",
      },
      settlement_status: {
        status: "verified",
        detail: "Settled in payout batch po_99184.",
      },
    },
    investigation_findings: {
      discovered:
        "Order remained in Pending Payment after TLS certificate rotation briefly rejected webhook callbacks.",
      evidence_sources: [
        "IndiPay-SIM Webhook Delivery Log",
        "Ingress Load Balancer Error Log",
      ],
      root_cause_hypothesis:
        "Temporary webhook endpoint 502 during TLS rotation.",
      confidence_strength: "HIGH",
      business_impact: "Delayed dispatch for ₹11,543.59 INR order.",
    },
    recovery_recommendation: {
      proposed_operation: "Transition order ORD-2026-88340 to Paid and emit fulfillment event",
      reason: "Payment verified as captured and settled.",
      expected_result: "Order transitions to Paid and enters fulfillment.",
      risk: "Minimal",
      preconditions: ["Charge remains captured and unrefunded"],
      idempotency_reference: "rec_idem_88340_v1",
    },
    execution_report: {
      original_transaction: "TXN-2026-88340 (₹11,543.59 INR)",
      recovery_operation_executed: "Order state reconciliation (Pending Payment -> Paid)",
      records_affected: [
        "orders.ORD-2026-88340 (status: Paid)",
        "ledger_entries.le_994012 (reconciled)",
      ],
      event_publication_result: "Published order.paid (evt_bus_77412) — ACK received",
      independent_verification_results: [
        "Provider charge pay_ind_0091 confirmed Captured (₹11,543.59 INR)",
        "Commerce order ORD-2026-88340 confirmed Paid with matching amount",
      ],
      recovery_reference: "REC-2026-00419",
      manual_verification: {
        payment_provider_confirmed: false,
        commerce_system_confirmed: false,
        closed_at: null,
        confirmed_by: null,
      },
    },
  },
];

export const DEMO_ACTIVITIES: RecoveryActivityRecord[] = [
  {
    id: "act_00419",
    transaction_id: "txn_01j9k4w1",
    transaction_reference: "TXN-2026-88340",
    recovery_reference: "REC-2026-00419",
    operation_performed: "Order state reconciliation",
    status: "awaiting_verification",
    execution_timestamp: "2026-12-18T08:14:03Z",
    verification_result: "Passed automated checks",
    user_confirmation_status: "pending",
  },
  {
    id: "act_00418",
    transaction_id: "txn_01j9k8m2",
    transaction_reference: "TXN-2026-88412",
    recovery_reference: "REC-2026-00420",
    operation_performed: "Create missing order record",
    status: "pending",
    execution_timestamp: null,
    verification_result: "Awaiting approval",
    user_confirmation_status: "pending",
  },
  {
    id: "act_00415",
    transaction_id: "txn_01j9j1a0",
    transaction_reference: "TXN-2026-88290",
    recovery_reference: "REC-2026-00415",
    operation_performed: "Duplicate capture refund",
    status: "recovered",
    execution_timestamp: "2026-12-17T16:40:22Z",
    verification_result: "Verified & closed",
    user_confirmation_status: "confirmed",
  },
  {
    id: "act_00412",
    transaction_id: "txn_01j9h8c4",
    transaction_reference: "TXN-2026-88211",
    recovery_reference: "REC-2026-00412",
    operation_performed: "Bind orphaned payment intent",
    status: "failed",
    execution_timestamp: "2026-12-17T14:12:09Z",
    verification_result: "Precondition failed: inventory depleted",
    user_confirmation_status: "not_required",
  },
];

export function buildDemoOverview(
  transactions: TransactionRecord[],
  activities: RecoveryActivityRecord[]
): OverviewResponse {
  const requiresAttention = transactions.filter((t) =>
    ["requires_attention", "awaiting_approval", "awaiting_verification"].includes(
      t.incident_status
    )
  );
  const awaitingApproval = transactions.filter(
    (t) => t.incident_status === "awaiting_approval"
  ).length;
  const recoveredCount =
    142 +
    transactions.filter((t) => t.incident_status === "recovered").length;

  return {
    metrics: {
      transactions_monitored: 12847,
      transactions_requiring_attention: requiresAttention.length,
      recoveries_awaiting_approval: awaitingApproval,
      successfully_recovered_transactions: recoveredCount,
    },
    requires_attention: requiresAttention,
    recent_activity: activities.slice(0, 5),
    environment: "demo",
  };
}
