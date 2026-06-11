"""whoops — correlate wearable heart-rate data with calendar meetings.

Pipeline: provider adapters pull per-minute HR into a local cache,
calendar adapters produce meetings with attendees, the analysis layer
scores each meeting against its surrounding baseline and fits a ridge
model over attendees to estimate per-person marginal HR effects.
"""

__version__ = "0.1.0"
