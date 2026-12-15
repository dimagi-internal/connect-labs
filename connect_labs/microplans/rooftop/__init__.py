"""CHC RoofTop WA Picker: work areas for a household survey, picked from every round of a CHC LLO.

One LLO's opportunities, in round order (R0, R1, R2, ...), are read once: each one's work areas
(Connect's ``work_areas`` export) and its Health Service Delivery / No Children Found visits.
``select`` merges the rounds into one list of unique 50 m squares, gives each a combined status,
checks its 8 touching squares and decides which are eligible; the page picks per ward (most visits
first, or by hand on the map) and exports Connect's work-area upload CSV with 3 expected visits each.
"""
