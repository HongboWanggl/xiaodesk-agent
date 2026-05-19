/**

 * 模块职责：聊天页顶栏展示。

 */



import { UI_COPY } from "../constants/copy";



type Props = {

  onOpenMemory?: () => void;

};



export function ChatHeader({ onOpenMemory }: Props) {

  return (

    <header

      style={{

        display: "flex",

        alignItems: "center",

        justifyContent: "space-between",

        padding: "12px 16px",

        borderBottom: "1px solid #2a2c38",

        flexShrink: 0,

      }}

    >

      <div style={{ fontWeight: 700 }}>{UI_COPY.headerTitle}</div>

      <div style={{ display: "flex", alignItems: "center", gap: 10 }}>

        {onOpenMemory ? (

          <button

            type="button"

            onClick={onOpenMemory}

            style={{

              padding: "6px 12px",

              borderRadius: 8,

              border: "1px solid #3a3f55",

              background: "#252836",

              color: "#e8e8ef",

              fontSize: 12,

              fontWeight: 600,

              cursor: "pointer",

            }}

          >

            {UI_COPY.memoryButton}

          </button>

        ) : null}

        <span style={{ opacity: 0.65, fontSize: 12 }}>{UI_COPY.headerSubtitle}</span>

      </div>

    </header>

  );

}


