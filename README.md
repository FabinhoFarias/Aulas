# Matemática Essencial: Fundamentos e Aplicações

O site abre diretamente no livro digital. O sumário, a ordem dos capítulos e das seções são montados a partir do projeto LaTeX exportado do Overleaf.

## Atualizar o livro

Instale Tectonic e PyMuPDF em um ambiente virtual, substitua `Matematica_Essencial_Overleaf.zip` pela nova exportação corrigida do Overleaf e gere o livro:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python tools/build_book.py
```

O comando lê o ZIP sem deixar uma segunda cópia dos fontes no site, compila os desenhos TikZ/PGF em SVG vetorial recortado aos limites do desenho e atualiza `index.html`, `chapters/`, `illustrations/` e `book.css` na raiz.

Para usar outra exportação ou uma pasta extraída:

```bash
python3 tools/build_book.py caminho/para/projeto.zip
```

O projeto corrigido pronto para reenvio está em `Matematica_Essencial_Overleaf/`; também pode enviar diretamente `Matematica_Essencial_Overleaf.zip` ao Overleaf. O erro corrigido era um `\begin{itemize}` ausente em `MathBasics/Sets.tex`.

Fórmulas são renderizadas com MathJax pela CDN do jsDelivr. As figuras TikZ/PGF são SVGs vetoriais compilados localmente e incluídos nas páginas do livro.

## Formatar os arquivos do site

Instale as dependências do projeto uma vez e formate os arquivos HTML, CSS, JSON e Markdown com Prettier:

```bash
npm install
npm run format
```

Para apenas verificar se estão formatados:

```bash
npm run format:check
```

Execute `npm run format` depois de gerar o livro para identar novamente as páginas HTML.
