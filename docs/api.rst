API reference
=============

The package's identifiers and docstrings are in Portuguese, following INE's own
naming (``obter`` = fetch, ``periodo`` = period, ``valor`` = value); they are
rendered here as they are.

Client
------

.. autoclass:: ine.client.INEClient
   :members:
   :undoc-members:
   :show-inheritance:
   :exclude-members: distribution, project_url, default_base_url,
      default_timeout, rate_limit, default_rate, throttle_key, rate_limits,
      retry_policy, logger, error_class, key_env, key_params, key_header, key_required,
      missing_key_message, response_encoding, default_cache_ttl,
      force_user_agent, announce_each_attempt, default_connect_timeout

Metadata
--------

.. autoclass:: ine.models.Metadados
   :members:
   :undoc-members:

.. autoclass:: ine.models.Dimensao
   :members:
   :undoc-members:

.. autoclass:: ine.models.Categoria
   :members:
   :undoc-members:

Helpers
-------

.. autofunction:: ine.periods.parse_periodo

.. autofunction:: ine.parsing.to_number

.. autofunction:: ine.parsing.sem_acentos

Constants
---------

.. data:: ine.BASE_URL

   URL of the data endpoint, ``pindica.jsp``.

.. data:: ine.META_URL

   URL of the metadata endpoint, ``pindicaMeta.jsp``.

.. data:: ine.DEFAULT_LANG

   Default response language of :class:`ine.client.INEClient` (``"PT"``; ``"EN"``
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

.. autofunction:: ine.cli.cli

The console script ``ine`` runs it; it is also exported as ``ine.main``.
