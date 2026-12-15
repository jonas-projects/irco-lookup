"""The outside services the app talks to, and the app itself, in one place.

app.create_app() sets them once; tests put fakes here. Code reads them at the moment of use
(services.client.dictionaries()), never when a module is imported, so nothing connects at import.
"""

client = None       # boostlingo.Boostlingo: IRCO's scheduling system
places = None       # places.Places: the address search (Google Places, or the US Census geocoder)
healthtrio = None   # healthtrio.HealthTrio: the signed-in HealthTrio window
app = None          # the Flask app, for code that runs outside a web request (the timers)
