# Third-party notices

TalentAgent's own code is under the [MIT License](LICENSE). This file lists what it uses that is
not its own. None of it is copied into this repository: packages, images and the model are
downloaded when you install or build, and each stays under its own license. If you pass on an image
or a bundle that contains them, their terms apply to it.

Checked on 2026-12-28 against `uv.lock` and the pinned images.

## Embedding model

| Model | License | How it is used |
| --- | --- | --- |
| [BAAI/bge-small-en-v1.5](https://huggingface.co/BAAI/bge-small-en-v1.5) | MIT | The ONNX export from that repository, at a pinned revision, downloaded by `make model` |

## Data

| Data | Terms | In this repository |
| --- | --- | --- |
| [LinkedIn Job Postings](https://www.kaggle.com/datasets/arshkon/linkedin-job-postings), by Arsh Koneru | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) | No. Keep the data and database dumps out of it |
| Public Greenhouse and Lever job boards | The postings belong to the employers | Job titles, company names and posting ids in `eval/judgments/` |
| Skill vocabulary, `app/matching/skills.tsv` | MIT, written for this project | Yes |
| Evaluation profiles, `eval/profiles.jsonl` | MIT, made up for this project | Yes |

Company and product names are trademarks of their owners. TalentAgent is not affiliated with or
endorsed by any of them.

## Services and tools

Run as separate containers or programs, unmodified.

| Component | Version | License | Used for |
| --- | --- | --- | --- |
| [PostgreSQL](https://www.postgresql.org/about/licence/) | 17 | PostgreSQL License | Database |
| [pgvector](https://github.com/pgvector/pgvector) | image `pg17` | PostgreSQL License | Vector search |
| [Redis](https://redis.io/legal/licenses/) | 7.4 | RSALv2 or SSPLv1 | Match cache |
| [Apache Kafka](https://kafka.apache.org/) | 4.3.2 | Apache-2.0 | Events |
| [kafka_exporter](https://github.com/danielqsj/kafka_exporter) | 1.12.0 | Apache-2.0 | Kafka metrics |
| [Prometheus](https://github.com/prometheus/prometheus) | 3.17.0 | Apache-2.0 | Metrics and alerts |
| [Grafana](https://github.com/grafana/grafana) | 13.4.1 | AGPL-3.0-only | Dashboards |
| [Caddy](https://github.com/caddyserver/caddy) | 2.11.9 | Apache-2.0 | TLS in deployment |
| [k6](https://github.com/grafana/k6) | 2.4.0 | AGPL-3.0-only | Load tests |
| [Python](https://docs.python.org/3/license.html) | 3.12 | PSF-2.0 | Runtime and base image |
| [Terraform](https://github.com/hashicorp/terraform) | | BUSL-1.1 | Creating the AWS resources |

## Python packages

Licenses as each package declares them. Some are installed only on certain platforms.

### API and workers (59)

| Package | Version | License |
| --- | --- | --- |
| [aiokafka](https://pypi.org/project/aiokafka/0.15.0/) | 0.15.0 | Apache-2.0 |
| [alembic](https://pypi.org/project/alembic/1.20.1/) | 1.20.1 | MIT |
| [annotated-doc](https://pypi.org/project/annotated-doc/0.0.7/) | 0.0.7 | MIT |
| [annotated-types](https://pypi.org/project/annotated-types/0.8.0/) | 0.8.0 | MIT |
| [anyio](https://pypi.org/project/anyio/4.16.0/) | 4.16.0 | MIT |
| [asyncpg](https://pypi.org/project/asyncpg/0.32.0/) | 0.32.0 | Apache-2.0 |
| [boto3](https://pypi.org/project/boto3/1.45.8/) | 1.45.8 | Apache-2.0 |
| [botocore](https://pypi.org/project/botocore/1.45.8/) | 1.45.8 | Apache-2.0 |
| [certifi](https://pypi.org/project/certifi/2026.11.20/) | 2026.11.20 | MPL-2.0 |
| [click](https://pypi.org/project/click/8.5.1/) | 8.5.1 | BSD-3-Clause |
| [colorama](https://pypi.org/project/colorama/0.4.6/) | 0.4.6 | BSD-3-Clause |
| [fastapi](https://pypi.org/project/fastapi/0.168.3/) | 0.168.3 | MIT |
| [filelock](https://pypi.org/project/filelock/4.7.0/) | 4.7.0 | MIT |
| [flatbuffers](https://pypi.org/project/flatbuffers/26.12.11/) | 26.12.11 | Apache-2.0 |
| [fsspec](https://pypi.org/project/fsspec/2026.9.0/) | 2026.9.0 | BSD-3-Clause |
| [greenlet](https://pypi.org/project/greenlet/3.5.6/) | 3.5.6 | MIT AND PSF-2.0 |
| [h11](https://pypi.org/project/h11/0.16.0/) | 0.16.0 | MIT |
| [hf-xet](https://pypi.org/project/hf-xet/1.8.2/) | 1.8.2 | Apache-2.0 |
| [httpcore](https://pypi.org/project/httpcore/1.0.9/) | 1.0.9 | BSD-3-Clause |
| [httpcore2](https://pypi.org/project/httpcore2/2.18.1/) | 2.18.1 | BSD-3-Clause |
| [httptools](https://pypi.org/project/httptools/0.9.0/) | 0.9.0 | MIT |
| [httpx](https://pypi.org/project/httpx/0.29.0/) | 0.29.0 | BSD-3-Clause |
| [httpx2](https://pypi.org/project/httpx2/2.18.1/) | 2.18.1 | BSD-3-Clause |
| [httpx2-jsfetch](https://pypi.org/project/httpx2-jsfetch/1.0/) | 1.0 | BSD-3-Clause |
| [huggingface-hub](https://pypi.org/project/huggingface-hub/2.8.0/) | 2.8.0 | Apache-2.0 |
| [idna](https://pypi.org/project/idna/3.22/) | 3.22 | BSD-3-Clause |
| [jmespath](https://pypi.org/project/jmespath/1.1.0/) | 1.1.0 | MIT |
| [mako](https://pypi.org/project/mako/1.4.3/) | 1.4.3 | MIT |
| [markupsafe](https://pypi.org/project/markupsafe/3.0.4/) | 3.0.4 | BSD-3-Clause |
| [numpy](https://pypi.org/project/numpy/2.5.5/) | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| [onnxruntime](https://pypi.org/project/onnxruntime/1.32.0/) | 1.32.0 | MIT |
| [opentelemetry-api](https://pypi.org/project/opentelemetry-api/1.46.2/) | 1.46.2 | Apache-2.0 |
| [packaging](https://pypi.org/project/packaging/26.4/) | 26.4 | Apache-2.0 OR BSD-2-Clause |
| [pgvector](https://pypi.org/project/pgvector/0.5.1/) | 0.5.1 | MIT |
| [prometheus-client](https://pypi.org/project/prometheus-client/0.27.0/) | 0.27.0 | Apache-2.0 AND BSD-2-Clause |
| [protobuf](https://pypi.org/project/protobuf/7.37.1/) | 7.37.1 | BSD-3-Clause |
| [pyahocorasick](https://pypi.org/project/pyahocorasick/2.3.1/) | 2.3.1 | BSD-3-Clause and Public-Domain |
| [pydantic](https://pypi.org/project/pydantic/2.14.4/) | 2.14.4 | MIT |
| [pydantic-core](https://pypi.org/project/pydantic-core/2.50.5/) | 2.50.5 | MIT |
| [pydantic-settings](https://pypi.org/project/pydantic-settings/2.16.4/) | 2.16.4 | MIT |
| [pyjwt](https://pypi.org/project/pyjwt/2.15.1/) | 2.15.1 | MIT |
| [python-dateutil](https://pypi.org/project/python-dateutil/4.0.0/) | 4.0.0 | BSD-3-Clause |
| [python-dotenv](https://pypi.org/project/python-dotenv/1.2.4/) | 1.2.4 | BSD-3-Clause |
| [pyyaml](https://pypi.org/project/pyyaml/6.0.5/) | 6.0.5 | MIT |
| [redis](https://pypi.org/project/redis/8.2.1/) | 8.2.1 | MIT |
| [s3transfer](https://pypi.org/project/s3transfer/0.19.5/) | 0.19.5 | Apache-2.0 |
| [sqlalchemy](https://pypi.org/project/sqlalchemy/2.1.10/) | 2.1.10 | MIT |
| [starlette](https://pypi.org/project/starlette/1.11.2/) | 1.11.2 | BSD-3-Clause |
| [tokenizers](https://pypi.org/project/tokenizers/1.0.0/) | 1.0.0 | Apache-2.0 |
| [tqdm](https://pypi.org/project/tqdm/4.70.2/) | 4.70.2 | MPL-2.0 AND MIT |
| [truststore](https://pypi.org/project/truststore/0.10.5/) | 0.10.5 | MIT |
| [typing-extensions](https://pypi.org/project/typing-extensions/4.16.0/) | 4.16.0 | PSF-2.0 |
| [typing-inspection](https://pypi.org/project/typing-inspection/0.4.5/) | 0.4.5 | MIT |
| [tzdata](https://pypi.org/project/tzdata/2026.6/) | 2026.6 | Apache-2.0 |
| [urllib3](https://pypi.org/project/urllib3/2.8.1/) | 2.8.1 | MIT |
| [uvicorn](https://pypi.org/project/uvicorn/0.58.0/) | 0.58.0 | BSD-3-Clause |
| [uvloop](https://pypi.org/project/uvloop/0.24.0/) | 0.24.0 | MIT OR Apache-2.0 |
| [watchfiles](https://pypi.org/project/watchfiles/1.3.0/) | 1.3.0 | MIT |
| [websockets](https://pypi.org/project/websockets/17.4/) | 17.4 | BSD-3-Clause |

### Job-search page (23)

Added by the `assistant` dependency group.

| Package | Version | License |
| --- | --- | --- |
| [anthropic](https://pypi.org/project/anthropic/2.25.0/) | 2.25.0 | Apache-2.0 |
| [charset-normalizer](https://pypi.org/project/charset-normalizer/3.5.3/) | 3.5.3 | MIT |
| [distro](https://pypi.org/project/distro/1.9.0/) | 1.9.0 | Apache-2.0 |
| [docstring-parser](https://pypi.org/project/docstring-parser/0.18.0/) | 0.18.0 | MIT |
| [jiter](https://pypi.org/project/jiter/0.21.0/) | 0.21.0 | MIT |
| [jsonpatch](https://pypi.org/project/jsonpatch/1.49/) | 1.49 | BSD-3-Clause |
| [jsonpointer](https://pypi.org/project/jsonpointer/3.13/) | 3.13 | BSD-3-Clause |
| [langchain-core](https://pypi.org/project/langchain-core/1.9.6/) | 1.9.6 | MIT |
| [langchain-protocol](https://pypi.org/project/langchain-protocol/0.0.22/) | 0.0.22 | MIT |
| [langgraph](https://pypi.org/project/langgraph/1.3.6/) | 1.3.6 | MIT |
| [langgraph-checkpoint](https://pypi.org/project/langgraph-checkpoint/4.4.2/) | 4.4.2 | MIT |
| [langgraph-prebuilt](https://pypi.org/project/langgraph-prebuilt/1.2.0/) | 1.2.0 | MIT |
| [langgraph-sdk](https://pypi.org/project/langgraph-sdk/0.4.17/) | 0.4.17 | MIT |
| [langsmith](https://pypi.org/project/langsmith/0.18.3/) | 0.18.3 | MIT |
| [meteorjson](https://pypi.org/project/meteorjson/3.13.0/) | 3.13.0 | MPL-2.0 AND (Apache-2.0 OR MIT) |
| [ormsgpack](https://pypi.org/project/ormsgpack/1.13.1/) | 1.13.1 | Apache-2.0 OR MIT |
| [requests](https://pypi.org/project/requests/2.34.2/) | 2.34.2 | Apache-2.0 |
| [requests-toolbelt](https://pypi.org/project/requests-toolbelt/1.0.0/) | 1.0.0 | Apache-2.0 |
| [sniffio](https://pypi.org/project/sniffio/1.3.1/) | 1.3.1 | MIT OR Apache-2.0 |
| [tenacity](https://pypi.org/project/tenacity/9.2.1/) | 9.2.1 | Apache-2.0 |
| [uuid-utils](https://pypi.org/project/uuid-utils/1.3.0/) | 1.3.0 | BSD-3-Clause |
| [xxhash](https://pypi.org/project/xxhash/4.1.0/) | 4.1.0 | BSD-2-Clause |
| [zstandard](https://pypi.org/project/zstandard/0.26.0/) | 0.26.0 | BSD-3-Clause |

### Development and tests (24)

| Package | Version | License |
| --- | --- | --- |
| [ast-serialize](https://pypi.org/project/ast-serialize/0.13.1/) | 0.13.1 | MIT |
| [aws-lambda-powertools](https://pypi.org/project/aws-lambda-powertools/3.42.2/) | 3.42.2 | MIT-0 |
| [cffi](https://pypi.org/project/cffi/2.1.1/) | 2.1.1 | MIT-0 |
| [coverage](https://pypi.org/project/coverage/7.18.0/) | 7.18.0 | Apache-2.0 |
| [cryptography](https://pypi.org/project/cryptography/51.0.1/) | 51.0.1 | Apache-2.0 OR BSD-3-Clause |
| [docker](https://pypi.org/project/docker/7.2.0/) | 7.2.0 | Apache-2.0 |
| [iniconfig](https://pypi.org/project/iniconfig/2.3.1/) | 2.3.1 | MIT |
| [librt](https://pypi.org/project/librt/0.17.0/) | 0.17.0 | MIT |
| [moto](https://pypi.org/project/moto/5.2.7/) | 5.2.7 | Apache-2.0 |
| [mypy](https://pypi.org/project/mypy/2.5.0/) | 2.5.0 | MIT |
| [mypy-extensions](https://pypi.org/project/mypy-extensions/1.2.0/) | 1.2.0 | MIT |
| [pathspec](https://pypi.org/project/pathspec/1.1.1/) | 1.1.1 | MPL-2.0 |
| [pluggy](https://pypi.org/project/pluggy/1.7.0/) | 1.7.0 | MIT |
| [py-partiql-parser](https://pypi.org/project/py-partiql-parser/0.6.3/) | 0.6.3 | MIT |
| [pycparser](https://pypi.org/project/pycparser/3.12/) | 3.12 | BSD-3-Clause |
| [pygments](https://pypi.org/project/pygments/2.21.0/) | 2.21.0 | BSD-2-Clause |
| [pytest](https://pypi.org/project/pytest/9.2.0/) | 9.2.0 | MIT |
| [pytest-asyncio](https://pypi.org/project/pytest-asyncio/1.5.0/) | 1.5.0 | Apache-2.0 |
| [pytest-cov](https://pypi.org/project/pytest-cov/7.1.0/) | 7.1.0 | MIT |
| [pywin32](https://pypi.org/project/pywin32/312/) | 312 | PSF-2.0 |
| [responses](https://pypi.org/project/responses/0.26.3/) | 0.26.3 | Apache-2.0 |
| [ruff](https://pypi.org/project/ruff/0.17.8/) | 0.17.8 | MIT |
| [werkzeug](https://pypi.org/project/werkzeug/3.1.9/) | 3.1.9 | BSD-3-Clause |
| [xmltodict](https://pypi.org/project/xmltodict/1.1.1/) | 1.1.1 | MIT |
