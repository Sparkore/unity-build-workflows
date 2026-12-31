# In-app products on Google Play and the App Store

`sync-iap-products.yml` creates and updates a game's real-money products from one CSV in the project. The CSV is the only source; prices and texts are not edited on the stores.

| Part | File |
|---|---|
| Reusable workflow | `.github/workflows/sync-iap-products.yml` |
| Logic | `scripts/iap/sync_iap_products.py` (Python standard library + `openssl`) |
| Caller to copy | `templates/consumer-40-sync-iap-products.yml` |
| Tests | `tests/test_sync_iap_products.py` (offline, fake stores) |

**Status:** in use: products, prices and review pictures were written to both stores by it. Start with `check`.

## Set it up

1. Copy the template to `.github/workflows/40-sync-iap-products.yml` and set `csv-path`. GitHub only offers it after it is on the default branch.
2. Secrets (the same names as the release workflows):

   | Secret | For |
   |---|---|
   | `GOOGLE_PLAY_SERVICE_ACCOUNT_JSON` | Google Play. The account may view financial data and manage store presence |
   | `APP_STORE_CONNECT_KEY_ID`, `APP_STORE_CONNECT_PRIVATE_KEY` | App Store. The key's role is App Manager or Admin |
   | `APP_STORE_CONNECT_ISSUER_ID` | Team keys only. For an individual key leave it unset, or set `individual` when the repository has a team key |

3. The app must exist on both stores. Google Play needs a payments profile and one uploaded build with the billing library. The App Store needs the Paid Apps agreement.
4. Give the `production` environment required reviewers: `apply` runs in it, so each write then waits for an approval. Without reviewers, whoever may start the workflow may write to the stores.

## The CSV

One row per product. Other columns are ignored, and a row without an `Id` is skipped, so the game can keep its rewards in the same file.

| Column | Rule |
|---|---|
| `Id` | a-z, 0-9 and `_`. The store ID is `<app-id>.<Id>`, at most 100 characters. Never reuse one that a store already had |
| `Type` | `Consumable` (the only type that is synced) |
| `PriceUsd` | USA price, above 0, at most 2 decimals. The App Store only has fixed price steps; a wrong one is reported with the nearest |
| `Name` | en-US name, 2 to 30 characters |
| `Description` | en-US text, 1 to 45 characters |
| `Active` | `TRUE` = on sale, `FALSE` = not on sale |

### ExchangePackage CSV

A CSV with a `PackageId` column is read as an ExchangePackage blueprint: every row whose `PaymentType` is `IAP` is a product, the others are ignored. The rules above apply to:

| Product | Column |
|---|---|
| Store ID | `CostAssetId`, the full ID. It must start with `<app-id>.`, so a file for another app stops the run |
| `Type` | `ProductType` |
| `PriceUsd` | `CostAmount` |
| `Name`, `Description` | `PackageName`, `PackageDescription` of the package's first row |
| `Active` | Optional `Active` column of the package's first row. Without it, the product is on sale |

Any mistake stops the run before a store is contacted.

When the CSV is in a folder per data version, write `{version}` in `csv-path`. It is replaced by the `version` input, or by the `version-key` line (default `currentBlueprintVersion`) of `version-file`.

## Inputs

| Input | Default | Meaning |
|---|---|---|
| `csv-path` | required | The product CSV |
| `app-id` | required | Android package name and iOS bundle ID |
| `mode` | `check` | `check` compares, `apply` writes and then reads the stores again |
| `store` | `both` | `both`, `google`, `apple` |
| `version`, `version-file`, `version-key` | | See above |
| `off-sale` | | Products that are no longer in the CSV and must not be on sale, by `Id`, comma-separated |
| `apply-environment` | `production` | GitHub Environment of an `apply` run |
| `check-environment` | | GitHub Environment of a `check` run. Set it when the store keys are in an environment, else a check signs in with the repository's keys, or none |
| `toolkit-repo`, `toolkit-ref` | `Sparkore/unity-build-workflows`, `v7` | Where the script comes from. Keep the ref equal to the one in `uses:` |

## What a sync does

- It never deletes a product. One that is not in the CSV is only reported, with whether it is still on sale. To stop selling it, name it in `off-sale` (`--off-sale` in a local run). A row in the CSV puts it back on sale later; a deleted ID could never be used again.
- A price is its own line in the report, in bold.
- Google Play: every other country gets the store's conversion of the USA price. A new price replaces the prices of all countries. Countries taken off sale by hand stay off.
- App Store: the USA is the base; Apple derives the other countries. A new price is refused when prices were set by hand for other countries or a later date.
- Texts in other languages stay as they are. A text change of an approved App Store product goes into a new version, which Apple reviews.
- `FALSE` takes a product off sale in every country. On the App Store, `TRUE` puts it back on sale in every country.
- The run fails when a store could not be read, a product was refused, or a difference is left after writing.

Not covered: subscriptions, non-consumables and sending products to review.

## Review pictures (App Store)

An App Store product stays at `MISSING_METADATA` until it has a picture of the screen that sells it. Only Apple's reviewers see it. Google Play needs none. Use the size of an iPhone screenshot; 1242 x 2208 was accepted.

Put one file per product, named `<store ID>.png` (or `.jpg`), in a folder and add `--screenshots <folder>` to a local run. A picture is uploaded when the product has none or another one; products without a file are left alone. The workflow does not take pictures: they are made on a machine with Unity, so upload them from there.

## The result

The run summary has a table per store. The artifact `iap-products` has the same as `iap-products.json`, for tools that start the workflow themselves:

```json
{
  "mode": "check", "appId": "com.company.game", "csv": "...", "problems": [],
  "stores": {
    "Google Play": {
      "status": "changes",
      "changes": [{"product": "pack_01", "field": "price", "old": "$3.99", "new": "$4.99", "applied": false, "error": ""}],
      "notes": []
    }
  }
}
```

`status` is `same`, `changes`, `applied` or `error` (then `error` may have the reason). `field` is `product`, `text`, `price`, `sale` or `screenshot`. To find a run it started, a tool passes its own `request-id`; the template puts it in the run's name.

## Run it locally

```bash
export GOOGLE_PLAY_SERVICE_ACCOUNT_JSON="$(cat key.json)"
python3 scripts/iap/sync_iap_products.py --store google --app-id com.company.game --csv path/to/IapProduct.csv

# App Store, with review pictures. APP_STORE_CONNECT_KEY_ID and APP_STORE_CONNECT_PRIVATE_KEY are set.
python3 scripts/iap/sync_iap_products.py --store apple --mode apply --app-id com.company.game --csv path/to/IapProduct.csv --screenshots path/to/pictures
```
