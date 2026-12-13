#version 450
// 一个盖满视口的三角形（顶点 0,1,2 → (-1,-1) (3,-1) (-1,3)），不用顶点缓冲。
void main()
{
    vec2 p = vec2((gl_VertexIndex << 1) & 2, gl_VertexIndex & 2);
    gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
}
