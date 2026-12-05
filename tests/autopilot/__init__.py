import os

from tests.autopilot import persona

os.environ["AUTOPILOT_GLM"] = "0"   # tests never probe or use the real GLM server
# Tests never search the optional keyed sources or read the Keychain; the tests of those sources opt back in by
# passing their own http/credentials.
os.environ["AUTOPILOT_USAJOBS"] = "0"
os.environ["AUTOPILOT_WORKDAY"] = "0"
persona.install()                    # tests run as the fake persona, never the real autopilot/profile.json
