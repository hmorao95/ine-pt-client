API reference
=============

The package's identifiers and docstrings are in Portuguese, following INE's own
naming (``obter`` = fetch, ``periodo`` = period, ``valor`` = value); they are
rendered here as they are.

Client
------

.. autoclass:: ine.INEClient
   :members:
   :undoc-members:
   :show-inheritance:

Metadata
--------

.. autoclass:: ine.Metadados
   :members:
   :undoc-members:

.. autoclass:: ine.Dimensao
   :members:
   :undoc-members:

.. autoclass:: ine.Categoria
   :members:
   :undoc-members:

Helpers
-------

.. autofunction:: ine.parse_periodo

.. autofunction:: ine.to_number

.. autofunction:: ine.sem_acentos

Constants
---------

.. data:: ine.BASE_URL

   URL of the data endpoint, ``pindica.jsp``.

.. data:: ine.META_URL

   URL of the metadata endpoint, ``pindicaMeta.jsp``.

.. data:: ine.DEFAULT_LANG

   Default response language of :class:`ine.INEClient` (``"PT"``; ``"EN"``
   also works).

.. data:: ine.LIMITE_INE

   INE's published request limit, a ``wrapkit.http.RateLimit``: 15 requests
   per second (the page says 15–20). Every client keeps within it.

.. data:: ine.LIMITE_CATALOGO

   The rate used for dados.gov.pt, which publishes no limit: 1 request per
   second.

.. data:: ine.__version__

   The package version.

Command line
------------

.. autofunction:: ine.main
