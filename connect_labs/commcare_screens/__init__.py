"""Custom screens over a CommCare HQ project: what every such screen does, whoever is using it.

=================  ==================================================================
``client.py``      `HQClient`: CommCare HQ's own web APIs as `workspace_core.source.Source`,
                   for one signed-in user of one released app
``builds.py``      which build of an app is released
``operations.py``  the operations a screen can ask for, and how a request for one is read
                   and answered
``errors.py``      what a failed call to HQ says to a person
``store.py``       what is kept between requests, and that a person's data is only kept encrypted
=================  ==================================================================

Nothing here knows who the user is or which app they may use. A caller answers that, then hands over
an `HQClient`: ``connect_web/direct.py`` for a Connect worker, ``hqdata/screens.py`` for a person signed in with
CommCare HQ. ``docs/CUSTOM_SCREENS.md`` has the whole picture.
"""
