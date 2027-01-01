import { createContext, useContext, useState, type ComponentProps, type ReactNode } from 'react'
import * as TabsPrimitive from '@radix-ui/react-tabs'

// Adapted from the shadcn/ui Radix Tabs registry (MIT).
// Use the scoped Radix dependency and PySufler theme tokens.
const ActiveEditorTab = createContext<string | undefined>(undefined)

export function EditorTabs({value, defaultValue, onValueChange, ...props}: ComponentProps<typeof TabsPrimitive.Root>) {
  const [selected, setSelected] = useState(defaultValue)
  const active = value ?? selected
  return <ActiveEditorTab.Provider value={active}>
    <TabsPrimitive.Root {...props} value={active} onValueChange={next => {
      if (value === undefined) setSelected(next)
      onValueChange?.(next)
    }}/>
  </ActiveEditorTab.Provider>
}

export function EditorTabList({children, ...props}: ComponentProps<typeof TabsPrimitive.List>) {
  return <TabsPrimitive.List {...props} className="editor-tabs" data-slot="tabs-list">{children}</TabsPrimitive.List>
}

export function EditorTab({children, ...props}: ComponentProps<typeof TabsPrimitive.Trigger>) {
  return <TabsPrimitive.Trigger {...props} className="editor-tab" data-slot="tabs-trigger">{children}</TabsPrimitive.Trigger>
}

export function EditorPanel({children, value}: {children: ReactNode; value: string}) {
  const active = useContext(ActiveEditorTab)
  return <TabsPrimitive.Content value={value} forceMount hidden={active !== value} className="editor-panel" data-slot="tabs-content"
    data-editor-panel={value}>{children}</TabsPrimitive.Content>
}
