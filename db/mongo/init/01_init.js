// Initialize DataSentinel AI MongoDB database, sample collections, and read-only user.
db = db.getSiblingDB("datasentinel");

// Create read-only user for question answering
const existingUsers = db.getUsers().users || [];
if (!existingUsers.some((u) => u.user === "datasentinel_ro")) {
  db.createUser({
    user: "datasentinel_ro",
    pwd: "datasentinel_ro_pass",
    roles: [{ role: "read", db: "datasentinel" }],
  });
}

// 1. Customer Reviews (unstructured text + metadata)
if (db.reviews.countDocuments() === 0) {
  db.reviews.insertMany([
    {
      review_id: "REV-1001",
      region: "South",
      customer_name: "Magnolia Supply Co",
      product_sku: "DS-HUB-100",
      rating: 1,
      created_at: ISODate("2026-05-10T14:20:00Z"),
      title: "Severe shipping delay from Atlanta warehouse",
      text: "Our Sentinel Smart Hub order arrived 9 days late with crushed outer packaging. Two units failed power-on self-test, so we requested a full refund. Our account team said the Atlanta hub is severely backlogged.",
      tags: ["shipping_delay", "damaged_goods", "refund"],
    },
    {
      review_id: "REV-1002",
      region: "South",
      customer_name: "Gulf Coast Builders",
      product_sku: "DS-DOC-300",
      rating: 2,
      created_at: ISODate("2026-05-18T09:45:00Z"),
      title: "Repeated backorders and missing tracking updates",
      text: "We tried to expand our ProDock order in May, but the portal showed stock available while the South fulfillment center had zero inventory. Half of our crew waited nearly two weeks without tracking numbers.",
      tags: ["stockout", "fulfillment", "portal_sync"],
    },
    {
      review_id: "REV-1003",
      region: "South",
      customer_name: "Peachtree Foods",
      product_sku: "DS-CAM-200",
      rating: 2,
      created_at: ISODate("2026-05-24T16:10:00Z"),
      title: "Cancelled order due to regional carrier outage",
      text: "After waiting 6 days for dispatch in Georgia, we cancelled our VisionEdge 4K Camera order and bought from a local distributor offering same-week delivery and a 15% bundle discount.",
      tags: ["cancelled", "competitor_promo", "carrier_delay"],
    },
    {
      review_id: "REV-1004",
      region: "South",
      customer_name: "Magnolia Supply Co",
      product_sku: "DS-DOC-300",
      rating: 1,
      created_at: ISODate("2026-06-15T11:30:00Z"),
      title: "Firmware mismatch on replacement docks",
      text: "The replacement ProDock stations shipped in June still carried outdated firmware that disconnected from USB-C laptops during standby. Returned the batch until QA stabilizes.",
      tags: ["firmware_bug", "refund", "quality"],
    },
    {
      review_id: "REV-1005",
      region: "North",
      customer_name: "Apex Logistics",
      product_sku: "DS-CLD-400",
      rating: 5,
      created_at: ISODate("2026-05-06T10:00:00Z"),
      title: "Seamless CloudSync rollout across 12 sites",
      text: "Deployment across our Midwest depots took less than two hours. Real-time alerting and automated provisioning saved our ops team substantial manual work.",
      tags: ["cloudsync", "positive", "enterprise"],
    },
    {
      review_id: "REV-1006",
      region: "West",
      customer_name: "Sierra BioSystems",
      product_sku: "DS-HUB-100",
      rating: 5,
      created_at: ISODate("2026-06-20T17:15:00Z"),
      title: "Reliable hardware and fast Reno fulfillment",
      text: "Every Sentinel Smart Hub arrived next day from the Reno distribution hub with zero defects. Support answered our API webhook question in under 20 minutes.",
      tags: ["fast_shipping", "positive", "support"],
    },
    {
      review_id: "REV-1007",
      region: "East",
      customer_name: "Atlantic Freight",
      product_sku: "DS-CLD-400",
      rating: 4,
      created_at: ISODate("2026-06-11T13:05:00Z"),
      title: "Strong analytics, minor onboarding friction",
      text: "CloudSync Annual Plan gives our dispatchers clear visibility into fleet sensors. Initial SSO setup needed one support call, after which everything ran smoothly.",
      tags: ["cloudsync", "sso", "positive"],
    },
  ]);
}

// 2. Semi-structured JSON Activity Logs
if (db.activity_logs.countDocuments() === 0) {
  db.activity_logs.insertMany([
    {
      event_id: "EVT-9001",
      event_type: "warehouse_backlog_alert",
      region: "South",
      severity: "critical",
      timestamp: ISODate("2026-05-04T08:15:00Z"),
      metadata: {
        warehouse_id: "ATL-02",
        pending_orders: 148,
        avg_delay_hours: 112,
        cause: "conveyor_controller_failure",
      },
    },
    {
      event_id: "EVT-9002",
      event_type: "checkout_abandoned",
      region: "South",
      severity: "warning",
      timestamp: ISODate("2026-05-12T15:42:00Z"),
      metadata: {
        customer_segment: "SMB",
        estimated_delivery_days: 14,
        cart_value: 2450.0,
        reason: "delivery_sla_exceeded",
      },
    },
    {
      event_id: "EVT-9003",
      event_type: "rma_refund_spike",
      region: "South",
      severity: "high",
      timestamp: ISODate("2026-06-14T12:00:00Z"),
      metadata: {
        product_sku: "DS-DOC-300",
        firmware_version: "v1.4.0",
        refund_count_7d: 19,
        warehouse_id: "ATL-02",
      },
    },
    {
      event_id: "EVT-9004",
      event_type: "sla_met",
      region: "North",
      severity: "info",
      timestamp: ISODate("2026-06-06T11:20:00Z"),
      metadata: {
        warehouse_id: "CHI-01",
        on_time_rate_pct: 99.1,
        avg_delay_hours: 0,
      },
    },
    {
      event_id: "EVT-9005",
      event_type: "renewal_completed",
      region: "West",
      severity: "info",
      timestamp: ISODate("2026-06-19T18:05:00Z"),
      metadata: {
        customer_name: "Sierra BioSystems",
        plan: "CloudSync Annual Plan",
        seats: 120,
      },
    },
  ]);
}

// 3. Regional Operational Reports
if (db.reports.countDocuments() === 0) {
  db.reports.insertMany([
    {
      report_id: "REP-2026-05-S",
      region: "South",
      period: "2026-05",
      author: "Marcus Thorne",
      title: "May 2026 South Region Operations & Revenue Postmortem",
      text: "South region revenue fell sharply in May 2026 following a conveyor automation outage at the Atlanta (ATL-02) fulfillment hub between May 3 and May 14. Average dispatch time jumped to 4.7 days, triggering order cancellations and checkout abandonment. Additionally, a regional competitor launched a 15% hardware bundle promotion targeting Georgia and Florida SMB accounts.",
    },
    {
      report_id: "REP-2026-06-S",
      region: "South",
      period: "2026-06",
      author: "Marcus Thorne",
      title: "June 2026 South Region Recovery Update",
      text: "ATL-02 dispatch throughput returned to 85% capacity by mid-June, but ProDock USB-C Station units shipped with firmware v1.4.0 caused customer returns. A mandatory 10% goodwill discount helped retain Gulf Coast Builders while firmware v1.5.2 is rolled out.",
    },
    {
      report_id: "REP-2026-06-N",
      region: "North",
      period: "2026-06",
      author: "Elena Vance",
      title: "June 2026 North Region Performance Summary",
      text: "North region achieved record Q2 revenue driven by multi-site CloudSync Annual Plan expansions and 99.1% on-time fulfillment out of Chicago (CHI-01).",
    },
  ]);
}
