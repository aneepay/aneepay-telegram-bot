"""Raw webhook payload constants shared by webhook tests."""

PAYMENT_ID = "c2a93320-9226-4b0d-a2d3-67ed94bc9a6a"
CONFIRMED_EVENT_ID = "3f1c9b8e-2a4d-4c6e-9f1a-7b2c3d4e5f60"
REFUND_FULL_EVENT_ID = "7a9d2e6f-51b0-4c3a-8e2d-9f0a1b2c3d4e"
REFUND_PARTIAL_EVENT_ID = "b2c3d4e5-6f70-4a8b-9c0d-1e2f3a4b5c6d"
CANCELLED_EVENT_ID = "d4e5f6a7-8b9c-4d0e-af1b-2c3d4e5f6a7b"
GOLDEN_SECRET = "aneepay-test-webhook-secret-not-for-production"

CONFIRMED_RAW = (
    '{"version":2,"event_id":"3f1c9b8e-2a4d-4c6e-9f1a-7b2c3d4e5f60",'
    '"event_type":"payment.confirmed",'
    '"payment_id":"c2a93320-9226-4b0d-a2d3-67ed94bc9a6a",'
    '"operation_id":"258748766334788156948299107725649681002",'
    '"timestamp":"2026-12-20T12:34:56Z",'
    '"tx_hash":"0xabababababababababababababababababababababababababababababababab",'
    '"chain_id":137,"network":"polygon","is_sandbox":false,'
    '"fee":"0.050000","net_amount":"9.950000"}'
)
CONFIRMED_SIGNATURE = "8b9b3ce36b11e2311b2e28a49858293816cbcf79f2cf1d829ed13466633c45ef"

REFUND_FULL_RAW = (
    '{"version":2,"event_id":"7a9d2e6f-51b0-4c3a-8e2d-9f0a1b2c3d4e",'
    '"event_type":"payment.refunded",'
    '"payment_id":"c2a93320-9226-4b0d-a2d3-67ed94bc9a6a",'
    '"operation_id":"258748766334788156948299107725649681002",'
    '"timestamp":"2026-12-21T09:15:00Z","refund_id":"refund_01HZX8K4M5N6P7Q8R9S0T1U2V3",'
    '"refund_amount":"10.000000","payment_amount":"10.000000","is_full":true}'
)
REFUND_PARTIAL_RAW = (
    '{"version":2,"event_id":"b2c3d4e5-6f70-4a8b-9c0d-1e2f3a4b5c6d",'
    '"event_type":"payment.refunded",'
    '"payment_id":"c2a93320-9226-4b0d-a2d3-67ed94bc9a6a",'
    '"operation_id":"258748766334788156948299107725649681002",'
    '"timestamp":"2026-12-21T10:45:00Z","refund_id":"refund_01HZXA9B0C1D2E3F4G5H6J7K8L",'
    '"refund_amount":"4.000000","payment_amount":"10.000000","is_full":false}'
)
CANCELLED_RAW = (
    '{"version":2,"event_id":"d4e5f6a7-8b9c-4d0e-af1b-2c3d4e5f6a7b",'
    '"event_type":"subscription.cancelled",'
    '"payment_id":"c2a93320-9226-4b0d-a2d3-67ed94bc9a6a",'
    '"operation_id":"258748766334788156948299107725649681002",'
    '"timestamp":"2026-12-22T00:00:00Z","subscription_id":"sub_01HZXB2C3D4E5F6G7H8J9K0L1M",'
    '"status":"cancelled","reason":"expired"}'
)
LEGACY_RAW = (
    '{"version":1,"event_id":"c2a93320-9226-4b0d-a2d3-67ed94bc9a6a",'
    '"operation_id":258748766334788156948299107725649681002,'
    '"status":"success","timestamp":1766238896.0,'
    '"tx_hash":"0xabababababababababababababababababababababababababababababababab",'
    '"chain_id":137,"network":"polygon","is_sandbox":false,'
    '"fee":"0.050000","net_amount":"9.950000"}'
)
LEGACY_SIGNATURE = "2eb5cb3497d42120c57504cc2f9f4d7f3507341d7d2c142e5d10a42be70daf7e"
