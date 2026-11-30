# Ensure that Python's random number generator is initialized at start-up:

```
import random
random.seed()

# somewhere else in the code but so the value is fetched only once

PRINT_INTERVAL = os.environ.get('PRINT_INTERVAL', 1)}

```

----

Remove references to downloads field from the database and the schema.
There is no longer any limit on the number of downloads of a purchased poster.

----


```pseudocode
print_interval = random.rand(PRINT_INTERVAL);

Posters can be download as print-ready only after they've been purchased. 
After a poster has been downloaded, users cannot download another copy of their poster for another ${num2words.num2words(common.print_interval)} minutes. 
Any attempt causes Wikkit to notify the user by name that they have to wait `${PRINT_INTERVAL} minute${common.pluralize(PRINT_INTERVAL)} + `, or until ${*calculated time*}` if PRINT_INTERVAL < os.environ('PRINT_INTERVAL_THRESHOLD, 3) else ""}` before they ("you") can download another copy of their ("your") poster.`
```

----

Create a new /system/unprint endpoint which simply reverses the last purchase for the user's poster.

