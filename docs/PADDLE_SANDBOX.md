# Paddle test mode

Syllo uses **Paddle Billing** in Paddle's sandbox only. Live payments cannot be switched
on by configuration: live keys are refused at startup, `BILLING_ENABLED=true` is refused
for Paddle, and the API address is the sandbox one. Never use a real card in test mode.

## Who can use test checkout

- `ENVIRONMENT=development`: every signed-in user.
- `ENVIRONMENT=production`: admins, plus the emails in `PADDLE_SANDBOX_TESTERS`.
  Everyone else sees "Coming soon". Without this limit anyone could use Paddle's
  published test cards to get paid helps, which cost real money at Google.
  A tester must sign in with Google at least once, which proves the email is theirs.

`/admin/billing` opens only for the admin whose email is `ADMIN_EMAIL`.

## Turn it on in Coolify

1. Back up the MySQL database.
2. Deploy the code with `PADDLE_SANDBOX_ENABLED=false`. The API applies the database
   migration by itself before it starts.
3. In Paddle, do the two dashboard settings below with `https://syllo.heysyntax.com`.
4. On the Syllo Compose resource, open Environment Variables and set the variables below,
   for runtime only. Set `PADDLE_SANDBOX_ENABLED=true` last: the API refuses to start if any
   other Paddle value is missing. Keep `BILLING_ENABLED=false` and `BILLING_PROVIDER=paddle`.
5. Redeploy. Coolify only passes new values to a new container.

No tunnel or extra domain is needed: the `web` service already forwards `/api/` to the API.
To switch it off again, set `PADDLE_SANDBOX_ENABLED=false` and redeploy.

## Variables

Set these in Coolify as above, or in `backend/.env` for a local server. Never put them in
`VITE_*` variables, chats or git.

| Name | Where to find it in the Paddle **sandbox** dashboard |
| --- | --- |
| `PADDLE_API_KEY` | Developer tools > Authentication > API keys. Starts `pdl_sdbx_apikey_` |
| `PADDLE_CLIENT_TOKEN` | Developer tools > Authentication > Client-side tokens. Starts `test_` |
| `PADDLE_WEBHOOK_SECRET` | Events > Notifications > your destination > Edit destination > secret key |
| `PADDLE_PRICE_SCHOLAR` | `pri_01m45nk31ayb8n2rmh1asm3f6h` (created October 5, 2026) |
| `PADDLE_PRICE_DEANS_LIST` | `pri_01m45nk44b6be8y90ytfyqwwdx` |
| `PADDLE_INTRO_DISCOUNT_ID` | `dsc_01m45nk55jdq27g4sysbw694fr` |
| `PADDLE_SANDBOX_ENABLED` | `true`, once all of the above are set |

`APP_URL` must be the address students use: `https://syllo.heysyntax.com` in Coolify, or for
example `http://localhost:5173` locally.

The API key needs: transactions read/write, subscriptions read/write, customers
read/write, customer portal sessions write, prices read, discounts read, adjustments read.
Paddle keys expire (90 days by default), so note the date.

### Dashboard settings

1. Checkout > Checkout settings > **Default payment link**: `<APP_URL>/checkout`.
   Paddle refuses to create a checkout without it. It must be `https`, so for local testing
   use the public site's address: Syllo opens its own checkout page either way.
2. Events > Notifications: add a destination
   `<APP_URL>/api/webhooks/paddle` with these events:
   `transaction.completed`, `transaction.updated`, `transaction.payment_failed`,
   `transaction.past_due`, `transaction.canceled`, `subscription.created`,
   `subscription.activated`, `subscription.updated`, `subscription.past_due`,
   `subscription.paused`, `subscription.resumed`, `subscription.canceled`,
   `adjustment.created`, `adjustment.updated`.
   Only a local server needs an HTTPS tunnel to port 8000 (Paddle suggests Hookdeck).
   Without one, Syllo still picks payments up by asking Paddle directly, but only
   while someone has the confirmation or billing page open.

### Catalog

`tools/paddle-catalog` creates or checks the products, prices and introductory discount.
It refuses live keys. Without `--create` it changes nothing.

```powershell
cd tools/paddle-catalog
npm install --ignore-scripts
npm run setup -- --create
```

| Plan | First three months | Renewal | Monthly helps |
| --- | --- | --- | --- |
| Scholar | $6.99 | $8.99 | 250 |
| Dean's List | $11.99 | $13.99 | 800 |

USD, tax added by Paddle at checkout, no free trial. The introductory price is for a
student's first subscription only.

## How paid access is decided

One rule, in `backend/app/services/entitlements.py`: a plan is open while a **completed
Paddle payment** covers today. The browser, the success page and a subscription's status
cannot open it, and admins cannot grant it by hand.

| What happens | Result |
| --- | --- |
| Renewal is late or fails | 3 days of grace after the paid period, then Freshman |
| Upgrade | Charged pro rata now; opens when that payment completes. The extra helps are given in the same proportion until the next full payment |
| New month while a renewal is unpaid | No new helps until it is paid |
| Downgrade | The dearer plan stays until its paid period ends; no charge today |
| Cancel | Plan stays until the paid period ends. During a failed payment it ends at once |
| Full refund or chargeback | Access ends at once, including any upgrade that topped up that payment. The subscription is **not** cancelled by Paddle |
| Partial refund | Access stays |
| Paused | No access |
| Had a paid plan before Paddle billing | Keeps it at no cost (`users.kept_plan_id`, set once by migration 0016). A higher paid plan applies on top |

Study helps refill on the 1st of each month. Changing plan never returns used helps.

Webhooks (`backend/app/api/routes/paddle.py`) check the signature on the raw body, store
each event ID once and compare Paddle's `updated_at`, so repeats and late messages are
harmless. Genuine messages we cannot use get a 200, are stored as `rejected`, and appear on
`/admin/billing`.

## Test it

Cards (any name, any future expiry, any CVC): `4242 4242 4242 4242` succeeds,
`4000 0038 0000 0446` asks for 3D Secure, `4000 0000 0000 0002` is declined,
`4000 0027 6000 3184` succeeds first and declines on renewal.

1. Sign in, open Plans, choose Scholar and pay with the first card.
2. The confirmation page should say "You're on Scholar" and `/billing` should list $6.99.
3. On `/billing` try Change plan, Cancel plan, Keep my plan, Update card and View invoice.
4. In Paddle, refund the payment. The sandbox approves refunds about every 10 minutes.
5. To test a renewal, use Developer tools > Simulations, or change the next billing date
   of the subscription through Paddle's API.
6. Open `/admin/billing` as the owner.
7. Book a downgrade from Dean's List to Scholar, renew it (step 5) and check the renewal
   charges $8.99 once. The fake Paddle in our tests cannot prove this.

Automated tests use a fake Paddle (`backend/tests/paddle_fake.py`). The row-lock tests need
a disposable MySQL database: see `backend/tests/test_circle_mysql_concurrency.py`.

## Before going live

Live billing needs a separate, deliberate code change (keys, API address, environment, the
`config.py` guards). That change must also stop sandbox rows from counting, for example by
clearing test rows from the `paddle_*` tables first. Also needed: Paddle account
verification, website approval, live products, prices and discount, a live notification
destination and secret, a live default payment link, and published refund and terms pages.
