# MongoDB Atlas

**Author:** Manikanta Engalligi

MongoDB Atlas is used as a cloud document database for JSON documents. It is **not** read by the pipeline; the default document store is local JSON files (`DOCSTORE_BACKEND=local_json`).

## 1. What was set up

| Item | Value |
|---|---|
| Service | MongoDB Atlas, **M0 Free** cluster |
| Region | **Frankfurt, Germany** |
| Database | `o2c_db` |
| Collections used | `connection_test` (connection test, left empty) and `ecb_exchange_rates` (ECB demonstration) |
| Driver | PyMongo 4.20.3 (+ `dnspython`, needed for `mongodb+srv://` addresses) |
| Connection string | `MONGODB_URI` in `extension/.env` (never in code, reports or this documentation) |

The M0 free tier is shared and limited in storage, which is plenty for a demonstration.

## 2. Access setup (what Atlas requires)

Two things must be in place in the Atlas web console for the commands to connect:

1. **Database user** (Atlas > Database Access): a user with password authentication and read and write permission on database `o2c_db`. The tests insert and delete documents, so read-only access is not enough. The user's name and password appear only inside `MONGODB_URI`.
2. **Network Access** (Atlas > Network Access): the public IP address of the machine running the commands must be on the IP access list. Without an entry, the connection fails with a server-selection timeout. If your IP address changes (for example on a different network), add the new address.

The connection test passed from the project machine, which shows both are configured correctly. The exact user name and access-list entry are deliberately not recorded in this repository.

The connection string uses `mongodb+srv://`, which always uses TLS. The code accepts only `mongodb://` or `mongodb+srv://` values with no spaces, and never echoes the value in an error.

## 3. Settings

In `extension/.env`:

```text
MONGODB_URI=<value from Atlas "Connect" > "Drivers"; keep the quotes if they are in your file>
MONGODB_DATABASE=o2c_db
```

`.env.example` shows a placeholder only. `DOCSTORE_BACKEND` is deliberately **not** changed: it stays `local_json`, so the pipeline keeps using local files. If `DOCSTORE_BACKEND=atlas` were set, Bronze would look for ECB documents in the Atlas collection `ecb_fx_api`, which does not exist (the Stage 2 documents are stored locally). Do not set it unless you also move those documents.

If a password contains special characters, Atlas gives them percent-encoded (for example `%23` for `#`). Keep it that way: the settings loader cuts a value at a `#`.

## 4. Real connection test

```powershell
cd extension
$env:PYTHONPATH = "src;."
.\.venv\Scripts\python -m o2c_ext.docstore.atlas_check
```

It prints the database and collection and `MONGODB_URI: set (value hidden)`. Then:

1. Pings the server (sign-in and network access).
2. Inserts ONE small document into `o2c_db.connection_test` with `_id = conn-test-<random>`, containing only a purpose text, a timestamp and a random value.
3. Reads it back and compares it with what was written.
4. Deletes that one document by its `_id` and checks that the collection's document count is back to what it was.

The test document is deleted even if the read-back fails. If the ping fails, it prints a hint (for example "check the Atlas Network Access list") and only the error type, never connection details. It sends no project data and loads nothing in bulk. A passing run leaves an empty `connection_test` collection, which is normal.

**Result:** the real test passed (all four steps). That run was made once, interactively; it left no report file. The failure paths (timeout, bad password, changed or leftover document, bad URI) are covered by tests with a fake database only.

## 5. The adapter

`docstore/mongo.py` (`MongoDocStore`) offers the same operations as the local store: insert, get, find, count, delete, upsert and list collections. Documents are JSON objects with a string `_id`. The client is created lazily (first use), errors are reduced to the error type, and `ping()` makes one network round trip. The Atlas test and the ECB demonstration use only insert, get, count and delete-by-id; no replace or upsert.
