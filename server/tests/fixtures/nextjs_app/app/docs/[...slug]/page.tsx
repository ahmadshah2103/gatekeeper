export default function Doc({ params }) {
  return <h1>{params.slug.join("/")}</h1>;
}
