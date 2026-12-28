When Download is clicked on the editor page (`/layout/edit`), Wikkit asks the user by name whether they're ready to purchase their poster, after which they will be able to download a printable PDF but they won't be able to make any more changes to their poster.

Wikkit shows buttons <button data-sends="ready">I'm Ready to Download</button> and <button data-sends="cancel">My Poster Isn't Finished</button>

Wait for user input for the buttons.

If "ready", save pending editor changes and redirect to `/account/download?pid={pid}` for the poster being edited. For an unpurchased poster this displays a single large Buy button, centered in the viewport in the Aladin font. This is a placeholder for future Stripe checkout. Clicking Buy posts to `/account/purchase`, records the configured `POSTER_PRICE` in the `purchase` table, and redirects to `/layout/edit`. The purchased layout is read-only, automatically downloads the printable PDF once, and Wikkit thanks the user by name. Its Print button downloads again without purchasing again.

On `/posters/list`, each owned unpurchased poster has a Buy button that uses
the same confirmation and cancellation messages. Confirming opens checkout for
that specific poster; canceling leaves the selection unchanged.

`POST /system/unprint` with an empty JSON object reverses the signed-in user's selected poster purchase and returns a redirect to `/layout/edit`. It does not refund a Stripe payment or erase download history/cooldowns. Unowned or unpurchased posters cannot be reversed.

`/account/download` renders a purchased poster full-size and downloads it as a printable PDF. After each download, a poster cannot be downloaded again for a randomly selected whole number of minutes from 1 through `PRINT_INTERVAL` (default 1). Wikkit reports the remaining wait; if `PRINT_INTERVAL` is below `PRINT_INTERVAL_THRESHOLD` (default 3), the message also includes the time in UTC.