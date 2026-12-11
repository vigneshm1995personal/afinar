Flaky test: TestCheckout.test_payment_idempotency

Local repro (confirmed twice):
1. pytest tests/checkout/test_payment.py::TestCheckout::test_payment_idempotency -q
2. Fails ~1/5 runs with AssertionError: expected charge_id abc-111, got abc-222
3. Only fails when tests/checkout/conftest.py sets MOCK_STRIPE_DELAY=50 (default 0 passes).

Apply systematic-debugging; root cause not confirmed yet — treat delay hypothesis as open.