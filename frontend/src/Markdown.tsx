import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Copy } from 'lucide-react'

/** No raw HTML, images, navigable URLs, plugins with evaluation or remote assets. */
export function SafeMarkdown({text,onCopy}:{text:string;onCopy?:(text:string)=>void}) {
  return <Markdown remarkPlugins={[remarkGfm]} skipHtml urlTransform={()=>''} components={{
    a:({children})=><span className="markdown-link">{children}</span>,
    img:({alt})=><span className="hint">[Изображение скрыто{alt?`: ${alt}`:''}]</span>,
    pre:({children})=><div className="code-container">{children}</div>,
    code:({children,className})=>{
      const code=String(children)
      if(!code.endsWith('\n')&&!className)return <code>{children}</code>
      return <div className="code-block"><header><span>{className?.replace('language-','')||'Код'}</span>{onCopy&&<button title="Копировать код" aria-label="Копировать код" onClick={()=>onCopy(code)}><Copy size={14}/>Копировать</button>}</header><pre><code>{code}</code></pre></div>
    },
  }}>{text}</Markdown>
}
