"""``lucille floorplan``: an interactive map of a mainframe checkout.

The map is a self-contained HTML page (``floorplan/index.html``) drawn by the
viewer of `floorplan <https://github.com/haydenschmitty/floorplan>`_ (MIT,
vendored in ``assets/``) from the graph this package builds out of a
``lucille scan`` database: programs, copybooks, jobs and definition members
grouped into parts, the calls, includes and job steps between them, the
tables, datasets and IMS databases they use, and the CICS transactions that
start them.

- ``scan_data``: reads the scan database.
- ``graph``: groups the files into parts and writes the viewer's graph.
- ``page``: fills the viewer's page with the graph, under a
  Content-Security-Policy that runs only the page's own scripts.
- ``cli``: the ``lucille floorplan`` command line.
"""
